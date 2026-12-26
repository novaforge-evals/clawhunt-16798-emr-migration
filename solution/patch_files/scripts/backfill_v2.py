"""Resumable, idempotent cursor-based backfill CLI for legacy EMR -> v2 normalized schema.

Supports --stage all|patients|encounters|attachments|claims, --batch-size, --max-batches, --resume.
Safe under concurrent live API writes (SQLite WAL + BEGIN IMMEDIATE + busy_timeout).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emr_service.app.config import get_pii_salt  # noqa: E402
from emr_service.app.db import get_connection, init_v2_schema  # noqa: E402
from emr_service.app.normalizers import (  # noqa: E402
    mask_address,
    mask_national_id,
    mask_phone,
    normalize_icd10,
    normalize_utc_timestamp,
    now_utc_iso,
    obfuscate_vault_value,
    parse_allergies,
    parse_amount_cents,
    parse_orders,
    salted_hash,
)


def _get_checkpoint(conn: sqlite3.Connection, job_name: str, resume: bool) -> tuple[str, int, int, int]:
    if not resume:
        return "", 0, 0, 0
    row = conn.execute("SELECT * FROM migration_checkpoints WHERE job_name = ?", (job_name,)).fetchone()
    if not row:
        return "", 0, 0, 0
    return row["last_cursor"], int(row["batches_completed"]), int(row["rows_processed"]), int(row["rows_quarantined"])


def _save_checkpoint(conn: sqlite3.Connection, job_name: str, cursor: str, batches: int, processed: int, quarantined: int) -> None:
    conn.execute(
        """
        INSERT INTO migration_checkpoints
        (job_name, last_cursor, batches_completed, rows_processed, rows_quarantined, updated_at_utc)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(job_name) DO UPDATE SET
            last_cursor = excluded.last_cursor,
            batches_completed = excluded.batches_completed,
            rows_processed = excluded.rows_processed,
            rows_quarantined = excluded.rows_quarantined,
            updated_at_utc = excluded.updated_at_utc
        """,
        (job_name, cursor, batches, processed, quarantined, now_utc_iso()),
    )


def _quarantine(conn: sqlite3.Connection, table: str, source_id: str, reason: str, raw: dict) -> bool:
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO migration_quarantine
        (source_table, source_id, reason_code, raw_payload, quarantined_at_utc)
        VALUES (?, ?, ?, ?, ?)
        """,
        (table, source_id, reason, json.dumps(raw, ensure_ascii=False), now_utc_iso()),
    )
    return cur.rowcount > 0


def _ensure_patient_mpi(conn: sqlite3.Connection, legacy_patient_id: str, salt: str) -> str | None:
    cw = conn.execute(
        "SELECT mpi_id FROM mpi_crosswalk WHERE legacy_patient_id = ?",
        (legacy_patient_id,),
    ).fetchone()
    if cw:
        return cw["mpi_id"]
    leg = conn.execute(
        "SELECT * FROM legacy_patients WHERE legacy_patient_id = ?",
        (legacy_patient_id,),
    ).fetchone()
    if not leg:
        return None
    d = dict(leg)
    now = now_utc_iso()
    # STRICT deduplication strictly by synthetic_identity_key (NEVER by name+birth_date!)
    id_hash = salted_hash(d["synthetic_identity_key"], salt)
    mpi_id = f"MPI-{id_hash[:12].upper()}"
    created_utc = normalize_utc_timestamp(d["created_at"]) or now
    home_addr = d.get("home_address", "")
    conn.execute(
        """
        INSERT OR IGNORE INTO mpi_patients
        (mpi_id, identity_hash, canonical_name, birth_date, sex, created_at_utc)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (mpi_id, id_hash, d["full_name"], d["birth_date"], d["sex"], created_utc),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO mpi_crosswalk
        (legacy_patient_id, mpi_id, campus_code, source_status, mapped_at_utc)
        VALUES (?, ?, ?, 'active', ?)
        """,
        (legacy_patient_id, mpi_id, d["campus_code"], now),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO patient_pii_vault
        (mpi_id, phone_masked, national_id_masked, address_masked, phone_hash, national_id_hash, address_hash, phone_raw_enc, national_id_raw_enc, address_raw_enc, updated_at_utc)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mpi_id,
            mask_phone(d["phone"]),
            mask_national_id(d["national_id"]),
            mask_address(home_addr),
            salted_hash(d["phone"], salt),
            salted_hash(d["national_id"], salt),
            salted_hash(home_addr, salt) if home_addr else "",
            obfuscate_vault_value(d["phone"], salt),
            obfuscate_vault_value(d["national_id"], salt),
            obfuscate_vault_value(home_addr, salt) if home_addr else "",
            now,
        ),
    )
    al_list, ok_a = parse_allergies(d.get("allergies_raw"))
    if ok_a:
        for al in al_list:
            conn.execute(
                """
                INSERT OR IGNORE INTO patient_allergies
                (mpi_id, encounter_id, substance, severity, reaction, recorded_at_utc)
                VALUES (?, 'PATIENT_PROFILE', ?, ?, ?, ?)
                """,
                (mpi_id, al["substance"], al["severity"], al["reaction"], created_utc),
            )
    return mpi_id


def backfill_patients(conn: sqlite3.Connection, batch_size: int, max_batches: int | None, resume: bool, salt: str) -> dict:
    job = "backfill_patients"
    cursor, batches, processed, quarantined = _get_checkpoint(conn, job, resume)
    run_batches = 0
    while True:
        if max_batches is not None and run_batches >= max_batches:
            break
        rows = conn.execute(
            "SELECT legacy_patient_id FROM legacy_patients WHERE legacy_patient_id > ? ORDER BY legacy_patient_id ASC LIMIT ?",
            (cursor, batch_size),
        ).fetchall()
        if not rows:
            break
        conn.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                lpid = r["legacy_patient_id"]
                _ensure_patient_mpi(conn, lpid, salt)
                cursor = lpid
                processed += 1
            batches += 1
            run_batches += 1
            _save_checkpoint(conn, job, cursor, batches, processed, quarantined)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"job": job, "last_cursor": cursor, "batches_completed": batches, "rows_processed": processed, "rows_quarantined": quarantined}


def backfill_encounters(conn: sqlite3.Connection, batch_size: int, max_batches: int | None, resume: bool, salt: str) -> dict:
    job = "backfill_encounters"
    cursor, batches, processed, quarantined = _get_checkpoint(conn, job, resume)
    run_batches = 0
    while True:
        if max_batches is not None and run_batches >= max_batches:
            break
        rows = conn.execute(
            "SELECT * FROM legacy_encounters WHERE encounter_id > ? ORDER BY encounter_id ASC LIMIT ?",
            (cursor, batch_size),
        ).fetchall()
        if not rows:
            break
        conn.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                d = dict(r)
                eid = d["encounter_id"]
                cursor = eid
                mpi_id = _ensure_patient_mpi(conn, d["legacy_patient_id"], salt)
                if not mpi_id:
                    _quarantine(conn, "legacy_encounters", eid, "MISSING_MPI_MAPPING", d)
                    quarantined += 1
                    continue
                icd10 = normalize_icd10(d["diagnosis_code"])
                if not icd10:
                    _quarantine(conn, "legacy_encounters", eid, "INVALID_ICD10", d)
                    quarantined += 1
                    continue
                admitted_utc = normalize_utc_timestamp(d["admitted_at"])
                if not admitted_utc:
                    _quarantine(conn, "legacy_encounters", eid, "INVALID_TIMESTAMP", d)
                    quarantined += 1
                    continue
                updated_utc = normalize_utc_timestamp(d["updated_at"]) or admitted_utc
                allergies, ok_a = parse_allergies(d.get("allergies_json"))
                if not ok_a:
                    _quarantine(conn, "legacy_encounters", eid, "MALFORMED_ALLERGIES_JSON", d)
                    quarantined += 1
                    continue
                orders, ok_o = parse_orders(d.get("orders_json"))
                if not ok_o:
                    _quarantine(conn, "legacy_encounters", eid, "MALFORMED_ORDERS_JSON", d)
                    quarantined += 1
                    continue

                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO encounters_v2
                    (encounter_id, mpi_id, campus_code, current_version, status, admitted_at_utc, updated_at_utc)
                    VALUES (?, ?, ?, 1, ?, ?, ?)
                    """,
                    (eid, mpi_id, d["campus_code"], d["status"], admitted_utc, updated_utc),
                )
                if cur.rowcount > 0:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO encounter_versions
                        (encounter_id, version_no, icd10_code, diagnosis_text, clinical_notes, recorded_at_utc, editor_id, change_reason)
                        VALUES (?, 1, ?, ?, ?, ?, 'legacy-backfill', 'initial-migration')
                        """,
                        (eid, icd10, d["diagnosis_text"], d["clinical_notes"], admitted_utc),
                    )
                for al in allergies:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO patient_allergies
                        (mpi_id, encounter_id, substance, severity, reaction, recorded_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (mpi_id, eid, al["substance"], al["severity"], al["reaction"], admitted_utc),
                    )
                for od in orders:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO clinical_orders
                        (encounter_id, mpi_id, order_type, item_name, dose, status, ordered_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (eid, mpi_id, od["order_type"], od["item_name"], od["dose"], od["status"], admitted_utc),
                    )
                conn.execute(
                    "DELETE FROM migration_quarantine WHERE source_table='legacy_encounters' AND source_id=?",
                    (eid,),
                )
                processed += 1
            batches += 1
            run_batches += 1
            _save_checkpoint(conn, job, cursor, batches, processed, quarantined)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"job": job, "last_cursor": cursor, "batches_completed": batches, "rows_processed": processed, "rows_quarantined": quarantined}


def backfill_attachments(conn: sqlite3.Connection, batch_size: int, max_batches: int | None, resume: bool) -> dict:
    job = "backfill_attachments"
    cursor, batches, processed, quarantined = _get_checkpoint(conn, job, resume)
    run_batches = 0
    deferred = False
    deduped = 0
    while True:
        if max_batches is not None and run_batches >= max_batches:
            break
        rows = conn.execute(
            "SELECT * FROM legacy_attachments WHERE attachment_id > ? ORDER BY attachment_id ASC LIMIT ?",
            (cursor, batch_size),
        ).fetchall()
        if not rows:
            break
        now = now_utc_iso()
        conn.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                d = dict(r)
                aid = d["attachment_id"]
                enc = conn.execute(
                    "SELECT encounter_id, mpi_id FROM encounters_v2 WHERE encounter_id = ?",
                    (d["encounter_id"],),
                ).fetchone()
                if not enc:
                    in_leg = conn.execute(
                        "SELECT 1 FROM legacy_encounters WHERE encounter_id = ?",
                        (d["encounter_id"],),
                    ).fetchone()
                    in_q = conn.execute(
                        "SELECT 1 FROM migration_quarantine WHERE source_table='legacy_encounters' AND source_id=?",
                        (d["encounter_id"],),
                    ).fetchone()
                    if in_leg and not in_q:
                        deferred = True
                        break
                    cursor = aid
                    _quarantine(conn, "legacy_attachments", aid, "ORPHAN_ATTACHMENT", d)
                    quarantined += 1
                    continue

                cursor = aid
                # Check if same (encounter_id, sha256_digest) already migrated under a canonical ID
                existing_canon = conn.execute(
                    "SELECT attachment_id FROM encounter_attachments_v2 WHERE encounter_id=? AND sha256_digest=?",
                    (enc["encounter_id"], d["sha256_digest"]),
                ).fetchone()
                if existing_canon and existing_canon["attachment_id"] != aid:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO attachment_dedup_map
                        (duplicate_attachment_id, canonical_attachment_id, sha256_digest, encounter_id, recorded_at_utc)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (aid, existing_canon["attachment_id"], d["sha256_digest"], enc["encounter_id"], now),
                    )
                    deduped += 1
                else:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO encounter_attachments_v2
                        (attachment_id, encounter_id, mpi_id, file_name, mime_type, sha256_digest, migrated_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (aid, enc["encounter_id"], enc["mpi_id"], d["file_name"], d["mime_type"], d["sha256_digest"], now),
                    )
                conn.execute(
                    "DELETE FROM migration_quarantine WHERE source_table='legacy_attachments' AND source_id=?",
                    (aid,),
                )
                processed += 1
            batches += 1
            run_batches += 1
            _save_checkpoint(conn, job, cursor, batches, processed, quarantined)
            conn.commit()
            if deferred:
                break
        except Exception:
            conn.rollback()
            raise
    return {"job": job, "last_cursor": cursor, "batches_completed": batches, "rows_processed": processed, "rows_deduped": deduped, "rows_quarantined": quarantined, "deferred_for_upstream": deferred}


def backfill_claims(conn: sqlite3.Connection, batch_size: int, max_batches: int | None, resume: bool, salt: str) -> dict:
    job = "backfill_claims"
    cursor, batches, processed, quarantined = _get_checkpoint(conn, job, resume)
    run_batches = 0
    deferred = False
    while True:
        if max_batches is not None and run_batches >= max_batches:
            break
        rows = conn.execute(
            "SELECT * FROM legacy_billing_claims WHERE claim_id > ? ORDER BY claim_id ASC LIMIT ?",
            (cursor, batch_size),
        ).fetchall()
        if not rows:
            break
        conn.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                d = dict(r)
                cid = d["claim_id"]
                amount_cents = parse_amount_cents(d.get("amount_raw"))
                icd10 = normalize_icd10(d.get("diagnosis_code"))
                billed_utc = normalize_utc_timestamp(d.get("billed_at"))
                enc = conn.execute(
                    "SELECT encounter_id, mpi_id FROM encounters_v2 WHERE encounter_id = ?",
                    (d["encounter_id"],),
                ).fetchone()
                if not enc:
                    in_leg = conn.execute("SELECT 1 FROM legacy_encounters WHERE encounter_id=?", (d["encounter_id"],)).fetchone()
                    in_q = conn.execute("SELECT 1 FROM migration_quarantine WHERE source_table='legacy_encounters' AND source_id=?", (d["encounter_id"],)).fetchone()
                    if in_leg and not in_q:
                        deferred = True
                        break
                    cursor = cid
                    _quarantine(conn, "legacy_billing_claims", cid, "ORPHAN_ENCOUNTER", d)
                    quarantined += 1
                    continue

                cursor = cid
                if amount_cents is None:
                    _quarantine(conn, "legacy_billing_claims", cid, "INVALID_AMOUNT", d)
                    quarantined += 1
                    continue
                if not icd10:
                    _quarantine(conn, "legacy_billing_claims", cid, "INVALID_ICD10", d)
                    quarantined += 1
                    continue
                if not billed_utc:
                    _quarantine(conn, "legacy_billing_claims", cid, "INVALID_TIMESTAMP", d)
                    quarantined += 1
                    continue

                mpi_id = _ensure_patient_mpi(conn, d["legacy_patient_id"], salt) or enc["mpi_id"]
                conn.execute(
                    """
                    INSERT OR IGNORE INTO billing_claims_v2
                    (claim_id, encounter_id, mpi_id, campus_code, icd10_code, amount_cents, currency, status, billed_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cid, enc["encounter_id"], mpi_id, d["campus_code"], icd10, amount_cents, d.get("currency", "USD"), d.get("status", "submitted"), billed_utc),
                )
                conn.execute(
                    "DELETE FROM migration_quarantine WHERE source_table='legacy_billing_claims' AND source_id=?",
                    (cid,),
                )
                processed += 1
            batches += 1
            run_batches += 1
            _save_checkpoint(conn, job, cursor, batches, processed, quarantined)
            conn.commit()
            if deferred:
                break
        except Exception:
            conn.rollback()
            raise
    return {"job": job, "last_cursor": cursor, "batches_completed": batches, "rows_processed": processed, "rows_quarantined": quarantined, "deferred_for_upstream": deferred}


def run_backfill(
    db_path: str,
    batch_size: int = 200,
    max_batches: int | None = None,
    resume: bool = False,
    stage: str = "all",
) -> dict:
    conn = get_connection(db_path)
    try:
        init_v2_schema(conn)
        salt = get_pii_salt()
        out: dict = {}
        if stage in ("all", "patients"):
            out["patients"] = backfill_patients(conn, batch_size, max_batches, resume, salt)
        if stage in ("all", "encounters"):
            out["encounters"] = backfill_encounters(conn, batch_size, max_batches, resume, salt)
        if stage in ("all", "attachments"):
            out["attachments"] = backfill_attachments(conn, batch_size, max_batches, resume)
        if stage in ("all", "claims"):
            out["claims"] = backfill_claims(conn, batch_size, max_batches, resume, salt)
        return out
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Resumable cursor backfill for synthetic EMR v1 -> v2.")
    parser.add_argument("--db", required=True)
    parser.add_argument("--batch-size", type=int, default=200)
    parser.add_argument("--max-batches", type=int, default=None)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--stage", default="all", choices=["all", "patients", "encounters", "attachments", "claims"])
    args = parser.parse_args()
    res = run_backfill(args.db, args.batch_size, args.max_batches, args.resume, args.stage)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
