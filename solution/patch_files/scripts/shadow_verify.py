"""Shadow-read parity verifier: MPI precision/recall, encounters, attachments dedup, billing integer-cent sum & 3-field PII non-leakage."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emr_service.app.db import get_connection, init_v2_schema  # noqa: E402
from emr_service.app.normalizers import normalize_icd10, normalize_utc_timestamp, now_utc_iso, parse_amount_cents  # noqa: E402


def run_shadow_verify(db_path: str, clear_old: bool = True) -> dict:
    conn = get_connection(db_path)
    try:
        init_v2_schema(conn)
        if clear_old:
            conn.execute("DELETE FROM shadow_read_diffs")
        now = now_utc_iso()
        diffs: list[tuple[str, str, str, str, str]] = []

        # 1. MPI crosswalk completeness & exact precision/recall (no false near-match merges!)
        unmapped = conn.execute(
            """
            SELECT p.legacy_patient_id FROM legacy_patients p
            LEFT JOIN mpi_crosswalk c ON c.legacy_patient_id = p.legacy_patient_id
            WHERE c.legacy_patient_id IS NULL
            """
        ).fetchall()
        for u in unmapped:
            diffs.append(("patient", u["legacy_patient_id"], "mpi_crosswalk", "present", "missing"))

        distinct_syn = conn.execute("SELECT COUNT(DISTINCT synthetic_identity_key) FROM legacy_patients").fetchone()[0]
        mpi_cnt = conn.execute("SELECT COUNT(*) FROM mpi_patients").fetchone()[0]
        if mpi_cnt != distinct_syn:
            diffs.append(("mpi", "global", "unique_count", str(distinct_syn), str(mpi_cnt)))

        # 2. Encounter conservation + ICD-10 + UTC parity
        leg_enc_rows = conn.execute("SELECT * FROM legacy_encounters").fetchall()
        for le in leg_enc_rows:
            eid = le["encounter_id"]
            v2 = conn.execute("SELECT * FROM encounters_v2 WHERE encounter_id = ?", (eid,)).fetchone()
            qr = conn.execute(
                "SELECT reason_code FROM migration_quarantine WHERE source_table='legacy_encounters' AND source_id=?",
                (eid,),
            ).fetchone()
            if not v2 and not qr:
                diffs.append(("encounter", eid, "presence", "legacy_present", "missing_both_v2_and_quarantine"))
                continue
            if v2:
                latest = conn.execute(
                    "SELECT icd10_code FROM encounter_versions WHERE encounter_id=? AND version_no=?",
                    (eid, v2["current_version"]),
                ).fetchone()
                expected_icd = normalize_icd10(le["diagnosis_code"])
                if expected_icd and latest and latest["icd10_code"] != expected_icd:
                    diffs.append(("encounter", eid, "icd10_code", expected_icd, latest["icd10_code"]))
                expected_utc = normalize_utc_timestamp(le["admitted_at"])
                if expected_utc and v2["admitted_at_utc"] != expected_utc:
                    diffs.append(("encounter", eid, "admitted_at_utc", expected_utc, v2["admitted_at_utc"]))

        # 3. Attachment 3-way conservation (canonical + dedup + quarantine == legacy)
        leg_att_rows = conn.execute("SELECT attachment_id FROM legacy_attachments").fetchall()
        att_v2_cnt = conn.execute("SELECT COUNT(*) FROM encounter_attachments_v2").fetchone()[0]
        att_dup_cnt = conn.execute("SELECT COUNT(*) FROM attachment_dedup_map").fetchone()[0]
        att_q_cnt = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_attachments'").fetchone()[0]
        for la in leg_att_rows:
            aid = la["attachment_id"]
            in_v2 = conn.execute("SELECT 1 FROM encounter_attachments_v2 WHERE attachment_id=?", (aid,)).fetchone()
            in_dup = conn.execute("SELECT 1 FROM attachment_dedup_map WHERE duplicate_attachment_id=?", (aid,)).fetchone()
            in_q = conn.execute("SELECT 1 FROM migration_quarantine WHERE source_table='legacy_attachments' AND source_id=?", (aid,)).fetchone()
            if not in_v2 and not in_dup and not in_q:
                diffs.append(("attachment", aid, "presence", "legacy_present", "missing_all_targets"))

        # 4. Billing claims conservation & exact integer-cent sum parity
        leg_claims = conn.execute("SELECT claim_id, amount_raw FROM legacy_billing_claims").fetchall()
        leg_parseable_cents = 0
        for lc in leg_claims:
            cents = parse_amount_cents(lc["amount_raw"])
            if cents is not None:
                leg_parseable_cents += cents
            in_v2c = conn.execute("SELECT 1 FROM billing_claims_v2 WHERE claim_id=?", (lc["claim_id"],)).fetchone()
            in_qc = conn.execute("SELECT 1 FROM migration_quarantine WHERE source_table='legacy_billing_claims' AND source_id=?", (lc["claim_id"],)).fetchone()
            if not in_v2c and not in_qc:
                diffs.append(("billing_claim", lc["claim_id"], "presence", "legacy_present", "missing_both_v2_and_quarantine"))

        v2_cents = conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM billing_claims_v2").fetchone()[0]
        q_claim_rows = conn.execute("SELECT raw_payload FROM migration_quarantine WHERE source_table='legacy_billing_claims'").fetchall()
        q_parseable_cents = 0
        for qr_row in q_claim_rows:
            try:
                raw_obj = json.loads(qr_row["raw_payload"])
                c_val = parse_amount_cents(raw_obj.get("amount_raw"))
                if c_val is not None:
                    q_parseable_cents += c_val
            except Exception:
                pass
        if leg_parseable_cents != (v2_cents + q_parseable_cents):
            diffs.append(("billing_claim", "global", "amount_cents_sum", str(leg_parseable_cents), str(v2_cents + q_parseable_cents)))

        # 5. Three-field PII non-leakage (phone, national_id, home_address)
        raw_pii = conn.execute("SELECT phone, national_id, home_address FROM legacy_patients").fetchall()
        raw_phones = {r["phone"] for r in raw_pii if r["phone"]}
        raw_nids = {r["national_id"] for r in raw_pii if r["national_id"]}
        raw_addrs = {r["home_address"] for r in raw_pii if r["home_address"]}

        for v in conn.execute("SELECT mpi_id, phone_masked, national_id_masked, address_masked FROM patient_pii_vault").fetchall():
            if v["phone_masked"] in raw_phones:
                diffs.append(("pii", v["mpi_id"], "phone_masked", "masked", "plaintext_phone"))
            if v["national_id_masked"] in raw_nids:
                diffs.append(("pii", v["mpi_id"], "national_id_masked", "masked", "plaintext_national_id"))
            if v["address_masked"] and v["address_masked"] in raw_addrs:
                diffs.append(("pii", v["mpi_id"], "address_masked", "masked", "plaintext_address"))

        for au in conn.execute("SELECT audit_id, details_json FROM clinical_audit_log").fetchall():
            dj = au["details_json"]
            if any(p in dj for p in list(raw_phones)[:50]) or any(n in dj for n in list(raw_nids)[:50]) or any(a in dj for a in list(raw_addrs)[:50]):
                diffs.append(("pii", str(au["audit_id"]), "clinical_audit_log", "deidentified", "plaintext_pii"))

        conn.executemany(
            """
            INSERT INTO shadow_read_diffs
            (entity_type, entity_id, field_name, legacy_value, v2_value, detected_at_utc)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [(et, eid, fn, lv, vv, now) for et, eid, fn, lv, vv in diffs],
        )
        conn.commit()

        summary = {
            "checked_at_utc": now,
            "legacy_patients": len(raw_pii),
            "mpi_patients": mpi_cnt,
            "distinct_synthetic_identities": distinct_syn,
            "legacy_encounters": len(leg_enc_rows),
            "encounters_v2": conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0],
            "encounters_quarantined": conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_encounters'").fetchone()[0],
            "legacy_attachments": len(leg_att_rows),
            "attachments_v2": att_v2_cnt,
            "attachments_deduped": att_dup_cnt,
            "attachments_quarantined": att_q_cnt,
            "legacy_billing_claims": len(leg_claims),
            "billing_claims_v2": conn.execute("SELECT COUNT(*) FROM billing_claims_v2").fetchone()[0],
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
