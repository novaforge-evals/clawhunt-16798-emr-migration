"""Shadow-read parity verifier: MPI precision/recall, encounters, attachments dedup, billing integer-cent sum & 3-field PII non-leakage."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emr_service.app.db import get_connection, init_v2_schema  # noqa: E402
from emr_service.app.config import get_pii_salt  # noqa: E402
from emr_service.app.migration_repo import legacy_mpi, parity_diffs, resolve_patient_v2  # noqa: E402
from emr_service.app.normalizers import now_utc_iso, parse_amount_cents, redact_free_text_pii  # noqa: E402


def run_shadow_verify(db_path: str, clear_old: bool = True) -> dict:
    conn = get_connection(db_path)
    try:
        init_v2_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        if clear_old:
            conn.execute("DELETE FROM shadow_read_diffs WHERE entity_type LIKE 'offline:%'")
        now = now_utc_iso()
        salt = get_pii_salt()
        diffs: list[tuple[str, str, str, str, str]] = []

        def compare(entity, key, leg, v2):
            if not v2:
                diffs.append((entity, key, "missing_v2", "present", "missing"))
                return
            expected_mpi = legacy_mpi(conn, leg, salt)
            for field, old, new in parity_diffs(conn, entity, leg, v2, expected_mpi, salt):
                diffs.append((entity, key, field, old, new))

        # Each source ID must occur exactly once across its allowed destinations.
        def check_partition(entity, keys, *destinations):
            for key in sorted(set.union(keys, *destinations)):
                copies = sum(key in dest for dest in destinations)
                if key not in keys:
                    diffs.append((entity, key, "missing_legacy", "missing", "present"))
                elif copies != 1:
                    diffs.append((entity, key, "target_count", "1", str(copies)))

        def ids(query):
            return {r[0] for r in conn.execute(query)}

        def quarantine_ids(table):
            return {r[0] for r in conn.execute(
                "SELECT source_id FROM migration_quarantine WHERE source_table=?", (table,),
            )}

        patients = [dict(r) for r in conn.execute("SELECT * FROM legacy_patients")]
        links = dict(conn.execute("SELECT legacy_patient_id, mpi_id FROM mpi_crosswalk"))
        check_partition("patient", {p["legacy_patient_id"] for p in patients}, set(links))
        for patient in patients:
            key = patient["legacy_patient_id"]
            if key in links:
                compare("patient", key, patient, resolve_patient_v2(conn, links[key]))

        distinct_syn = len({p["synthetic_identity_key"] for p in patients})
        mpi_cnt = conn.execute("SELECT COUNT(*) FROM mpi_patients").fetchone()[0]
        if mpi_cnt != distinct_syn:
            diffs.append(("mpi", "global", "unique_count", str(distinct_syn), str(mpi_cnt)))

        leg_enc_rows = [dict(r) for r in conn.execute("SELECT * FROM legacy_encounters")]
        encounters = {r["encounter_id"]: dict(r) for r in conn.execute("SELECT * FROM encounters_v2")}
        enc_quarantine = quarantine_ids("legacy_encounters")
        check_partition("encounter", {r["encounter_id"] for r in leg_enc_rows},
                        set(encounters), enc_quarantine)
        for leg in leg_enc_rows:
            key = leg["encounter_id"]
            if key in encounters:
                v2 = encounters[key]
                latest = conn.execute(
                    """SELECT version_no, icd10_code FROM encounter_versions
                       WHERE encounter_id=? ORDER BY version_no DESC LIMIT 1""", (key,),
                ).fetchone()
                v2["latest_version"] = latest
                compare("encounter", key, leg, v2)

        leg_att_rows = ids("SELECT attachment_id FROM legacy_attachments")
        attachments = ids("SELECT attachment_id FROM encounter_attachments_v2")
        duplicates = ids("SELECT duplicate_attachment_id FROM attachment_dedup_map")
        quarantined = quarantine_ids("legacy_attachments")
        check_partition("attachment", leg_att_rows, attachments, duplicates, quarantined)

        leg_claims = [dict(r) for r in conn.execute("SELECT * FROM legacy_billing_claims")]
        claims = {r["claim_id"]: dict(r) for r in conn.execute("SELECT * FROM billing_claims_v2")}
        check_partition("billing_claim", {r["claim_id"] for r in leg_claims},
                        set(claims), quarantine_ids("legacy_billing_claims"))
        leg_parseable_cents = 0
        for leg in leg_claims:
            key = leg["claim_id"]
            leg_parseable_cents += parse_amount_cents(leg["amount_raw"]) or 0
            if key in claims:
                compare("billing_claim", key, leg, claims[key])

        v2_cents = sum(r["amount_cents"] for r in claims.values())
        q_claim_rows = conn.execute(
            "SELECT source_id, raw_payload FROM migration_quarantine WHERE source_table='legacy_billing_claims'"
        ).fetchall()
        q_parseable_cents = 0
        for row in q_claim_rows:
            try:
                payload = json.loads(row["raw_payload"])
                q_parseable_cents += parse_amount_cents(payload.get("amount_raw")) or 0
            except (ValueError, AttributeError, TypeError):
                diffs.append(("billing_claim", row["source_id"], "raw_payload", "object", "invalid"))
        if leg_parseable_cents != v2_cents + q_parseable_cents:
            diffs.append(("billing_claim", "global", "amount_cents_sum",
                          str(leg_parseable_cents), str(v2_cents + q_parseable_cents)))

        # Inspect every row and every known value, without echoing leaked text.
        raw_pii = {p[k].strip() for p in patients for k in ("phone", "national_id", "home_address") if p[k]}
        # Match the same escaping used for the decoded JSON, including quotes in addresses.
        literals = {json.dumps(v, ensure_ascii=False)[1:-1] for v in raw_pii if len(v) >= 5}
        short = {v for v in raw_pii if 0 < len(v) < 5}
        for table, query, key in (
            ("mpi_patients", "SELECT * FROM mpi_patients", "mpi_id"),
            ("patient_pii_vault", "SELECT mpi_id, phone_masked, national_id_masked, address_masked FROM patient_pii_vault", "mpi_id"),
            ("clinical_audit_log", "SELECT * FROM clinical_audit_log", "audit_id"),
        ):
            for row in conn.execute(query):
                values = dict(row)
                if table == "clinical_audit_log":
                    try:
                        values["details_json"] = json.loads(row["details_json"])
                    except (ValueError, TypeError):
                        diffs.append(("pii", str(row[key]), table, "valid JSON", "invalid"))
                text = json.dumps(values, ensure_ascii=False)
                free = values.get("canonical_name", values.get("details_json", ""))
                content = json.dumps(free, ensure_ascii=False)
                if (any(v in text for v in literals)
                        or any(isinstance(v, str) and v in short for v in values.values())
                        or redact_free_text_pii(content, short) != content):
                    diffs.append(("pii", str(row[key]), table, "deidentified", "plaintext_pii"))

        conn.executemany(
            """
            INSERT INTO shadow_read_diffs
            (entity_type, entity_id, field_name, legacy_value, v2_value, detected_at_utc)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [(f"offline:{et}", eid, fn, lv, vv, now) for et, eid, fn, lv, vv in diffs],
        )
        conn.commit()

        summary = {
            "checked_at_utc": now,
            "legacy_patients": len(patients),
            "mpi_patients": mpi_cnt,
            "distinct_synthetic_identities": distinct_syn,
            "legacy_encounters": len(leg_enc_rows),
            "encounters_v2": len(encounters),
            "encounters_quarantined": len(enc_quarantine),
            "legacy_attachments": len(leg_att_rows),
            "attachments_v2": len(attachments),
            "attachments_deduped": len(duplicates),
            "attachments_quarantined": len(quarantined),
            "legacy_billing_claims": len(leg_claims),
            "billing_claims_v2": len(claims),
            "billing_claims_quarantined": len(q_claim_rows),
            "legacy_parseable_cents": leg_parseable_cents,
            "v2_amount_cents": v2_cents,
            "quarantined_parseable_cents": q_parseable_cents,
            "diff_count": len(diffs),
            "diffs_sample": [
                {"entity_type": d[0], "entity_id": d[1], "field": d[2], "legacy": d[3], "v2": d[4]}
                for d in diffs[:20]
            ],
            "passed": len(diffs) == 0,
        }
        return summary
    finally:
        conn.close()


def main() -> None:
    p = argparse.ArgumentParser(description="Shadow-read parity verifier.")
    p.add_argument("--db", required=True)
    p.add_argument("--out", default="")
    args = p.parse_args()
    res = run_shadow_verify(args.db)
    txt = json.dumps(res, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(txt + "\n", encoding="utf-8")
    print(txt)
    if not res["passed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
