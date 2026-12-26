"""Shadow-read parity verifier between legacy EMR tables and migrated v2 schema."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emr_service.app.db import get_connection, init_v2_schema  # noqa: E402
from emr_service.app.normalizers import normalize_icd10, normalize_utc_timestamp, now_utc_iso  # noqa: E402


def run_shadow_verify(db_path: str, clear_old: bool = True) -> dict:
    conn = get_connection(db_path)
    try:
        init_v2_schema(conn)
        if clear_old:
            conn.execute("DELETE FROM shadow_read_diffs")
        now = now_utc_iso()
        diffs: list[tuple[str, str, str, str, str]] = []

        # 1. Check every legacy_patient has an mpi_crosswalk mapping
        unmapped = conn.execute(
            """
            SELECT p.legacy_patient_id
            FROM legacy_patients p
            LEFT JOIN mpi_crosswalk c ON c.legacy_patient_id = p.legacy_patient_id
            WHERE c.legacy_patient_id IS NULL
            """
        ).fetchall()
        for u in unmapped:
            diffs.append(("patient", u["legacy_patient_id"], "mpi_crosswalk", "present", "missing"))

        # 2. Encounter conservation (migrated + quarantined == legacy)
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

        # 3. Attachment conservation
        leg_att_rows = conn.execute("SELECT attachment_id FROM legacy_attachments").fetchall()
        for la in leg_att_rows:
            aid = la["attachment_id"]
            v2a = conn.execute("SELECT attachment_id FROM encounter_attachments_v2 WHERE attachment_id=?", (aid,)).fetchone()
            qra = conn.execute(
                "SELECT reason_code FROM migration_quarantine WHERE source_table='legacy_attachments' AND source_id=?",
                (aid,),
            ).fetchone()
            if not v2a and not qra:
                diffs.append(("attachment", aid, "presence", "legacy_present", "missing_both_v2_and_quarantine"))

        # 4. De-identification check: ensure raw phones / national_ids do not appear in clinical tables
        raw_pii = conn.execute("SELECT phone, national_id FROM legacy_patients").fetchall()
        raw_phones = {r["phone"] for r in raw_pii}
        raw_nids = {r["national_id"] for r in raw_pii}
        for p in conn.execute("SELECT mpi_id, canonical_name FROM mpi_patients").fetchall():
            if p["canonical_name"] in raw_phones or p["canonical_name"] in raw_nids:
                diffs.append(("pii", p["mpi_id"], "mpi_patients.canonical_name", "deidentified", "plaintext_pii"))
        for v in conn.execute("SELECT mpi_id, phone_masked, national_id_masked FROM patient_pii_vault").fetchall():
            if v["phone_masked"] in raw_phones:
                diffs.append(("pii", v["mpi_id"], "phone_masked", "masked", "plaintext_phone"))
            if v["national_id_masked"] in raw_nids:
                diffs.append(("pii", v["mpi_id"], "national_id_masked", "masked", "plaintext_national_id"))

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
            "mpi_patients": conn.execute("SELECT COUNT(*) FROM mpi_patients").fetchone()[0],
            "legacy_encounters": len(leg_enc_rows),
            "encounters_v2": conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0],
            "encounters_quarantined": conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_encounters'").fetchone()[0],
            "legacy_attachments": len(leg_att_rows),
            "attachments_v2": conn.execute("SELECT COUNT(*) FROM encounter_attachments_v2").fetchone()[0],
            "attachments_quarantined": conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_attachments'").fetchone()[0],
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
