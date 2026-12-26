"""Normalized v2 EMR repository: MPI dedup, PII vault, atomic dual-write, immutable versioning, routing & rollback."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from typing import Any

from .config import get_pii_salt
from .normalizers import (
    mask_national_id,
    mask_phone,
    normalize_icd10,
    normalize_utc_timestamp,
    now_utc_iso,
    obfuscate_vault_value,
    parse_allergies,
    parse_orders,
    salted_hash,
)

# Process-level write serializer to keep SQLite WAL dual-write transactions contention-free
_WRITE_LOCK = threading.RLock()


def _mpi_id_from_hash(id_hash: str) -> str:
    return f"MPI-{id_hash[:12].upper()}"


def upsert_patient_dual_write(conn: sqlite3.Connection, payload: dict[str, Any], salt: str | None = None) -> dict[str, Any]:
    s = salt or get_pii_salt()
    now = now_utc_iso()
    lpid = payload["legacy_patient_id"]
    syn_key = payload["synthetic_identity_key"]
    campus = payload["campus_code"]
    id_hash = salted_hash(syn_key, s)
    mpi_id = _mpi_id_from_hash(id_hash)
    created_utc = normalize_utc_timestamp(payload.get("created_at")) or now
    allergies_raw = payload.get("allergies_raw", "[]")
    allergies, _ = parse_allergies(allergies_raw)

    with _WRITE_LOCK:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO legacy_patients
                (legacy_patient_id, synthetic_identity_key, campus_code, full_name, birth_date, sex, phone, national_id, allergies_raw, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lpid, syn_key, campus, payload["full_name"], payload["birth_date"],
                    payload["sex"], payload["phone"], payload["national_id"],
                    allergies_raw if isinstance(allergies_raw, str) else json.dumps(allergies_raw, ensure_ascii=False),
                    created_utc,
                ),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO mpi_patients
                (mpi_id, identity_hash, canonical_name, birth_date, sex, created_at_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (mpi_id, id_hash, payload["full_name"], payload["birth_date"], payload["sex"], created_utc),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO mpi_crosswalk
                (legacy_patient_id, mpi_id, campus_code, source_status, mapped_at_utc)
                VALUES (?, ?, ?, 'active', ?)
                """,
                (lpid, mpi_id, campus, now),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO patient_pii_vault
                (mpi_id, phone_masked, national_id_masked, phone_hash, national_id_hash, phone_raw_enc, national_id_raw_enc, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mpi_id,
                    mask_phone(payload["phone"]),
                    mask_national_id(payload["national_id"]),
                    salted_hash(payload["phone"], s),
                    salted_hash(payload["national_id"], s),
                    obfuscate_vault_value(payload["phone"], s),
                    obfuscate_vault_value(payload["national_id"], s),
                    now,
                ),
            )
            for al in allergies:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO patient_allergies
                    (mpi_id, encounter_id, substance, severity, reaction, recorded_at_utc)
                    VALUES (?, 'PATIENT_PROFILE', ?, ?, ?, ?)
                    """,
                    (mpi_id, al["substance"], al["severity"], al["reaction"], created_utc),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    return resolve_patient_v2(conn, mpi_id) or {}


def resolve_mpi_id(conn: sqlite3.Connection, id_or_mpi: str) -> str | None:
    row = conn.execute("SELECT mpi_id FROM mpi_patients WHERE mpi_id = ?", (id_or_mpi,)).fetchone()
    if row:
        return row["mpi_id"]
    cw = conn.execute("SELECT mpi_id FROM mpi_crosswalk WHERE legacy_patient_id = ?", (id_or_mpi,)).fetchone()
    if cw:
        return cw["mpi_id"]
    return None


def resolve_patient_v2(conn: sqlite3.Connection, id_or_mpi: str) -> dict[str, Any] | None:
    mpi_id = resolve_mpi_id(conn, id_or_mpi)
    if not mpi_id:
        return None
    pat = conn.execute("SELECT * FROM mpi_patients WHERE mpi_id = ?", (mpi_id,)).fetchone()
    if not pat:
        return None
    vault = conn.execute(
        "SELECT phone_masked, national_id_masked, phone_hash, national_id_hash FROM patient_pii_vault WHERE mpi_id = ?",
        (mpi_id,),
    ).fetchone()
    cws = conn.execute(
        "SELECT legacy_patient_id, campus_code, source_status FROM mpi_crosswalk WHERE mpi_id = ? ORDER BY legacy_patient_id",
        (mpi_id,),
    ).fetchall()
    allergies = conn.execute(
        "SELECT DISTINCT substance, severity, reaction FROM patient_allergies WHERE mpi_id = ? ORDER BY substance",
        (mpi_id,),
    ).fetchall()
    return {
        "mpi_id": pat["mpi_id"],
        "identity_hash": pat["identity_hash"],
        "canonical_name": pat["canonical_name"],
        "birth_date": pat["birth_date"],
        "sex": pat["sex"],
        "created_at_utc": pat["created_at_utc"],
        "phone_masked": vault["phone_masked"] if vault else None,
        "national_id_masked": vault["national_id_masked"] if vault else None,
        "phone_hash": vault["phone_hash"] if vault else None,
        "national_id_hash": vault["national_id_hash"] if vault else None,
        "linked_legacy_ids": [dict(c) for c in cws],
        "allergies": [dict(a) for a in allergies],
    }


def _get_campus_flag(conn: sqlite3.Connection, campus_code: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM campus_routing_flags WHERE campus_code = ?", (campus_code,)).fetchone()
    if not row:
        return {"campus_code": campus_code, "read_mode": "legacy", "dual_write_enabled": 1}
    return dict(row)


def _ensure_patient_in_mpi(conn: sqlite3.Connection, legacy_patient_id: str, salt: str) -> str | None:
    cw = conn.execute("SELECT mpi_id FROM mpi_crosswalk WHERE legacy_patient_id = ?", (legacy_patient_id,)).fetchone()
    if cw:
        return cw["mpi_id"]
    leg = conn.execute("SELECT * FROM legacy_patients WHERE legacy_patient_id = ?", (legacy_patient_id,)).fetchone()
    if not leg:
        return None
    id_hash = salted_hash(leg["synthetic_identity_key"], salt)
    mpi_id = _mpi_id_from_hash(id_hash)
    now = now_utc_iso()
    created_utc = normalize_utc_timestamp(leg["created_at"]) or now
    conn.execute(
        """
        INSERT OR IGNORE INTO mpi_patients
        (mpi_id, identity_hash, canonical_name, birth_date, sex, created_at_utc)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (mpi_id, id_hash, leg["full_name"], leg["birth_date"], leg["sex"], created_utc),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO mpi_crosswalk
        (legacy_patient_id, mpi_id, campus_code, source_status, mapped_at_utc)
        VALUES (?, ?, ?, 'active', ?)
        """,
        (legacy_patient_id, mpi_id, leg["campus_code"], now),
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO patient_pii_vault
        (mpi_id, phone_masked, national_id_masked, phone_hash, national_id_hash, phone_raw_enc, national_id_raw_enc, updated_at_utc)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mpi_id,
            mask_phone(leg["phone"]),
            mask_national_id(leg["national_id"]),
            salted_hash(leg["phone"], salt),
            salted_hash(leg["national_id"], salt),
            obfuscate_vault_value(leg["phone"], salt),
            obfuscate_vault_value(leg["national_id"], salt),
            now,
        ),
    )
    return mpi_id


def create_encounter_dual_write(conn: sqlite3.Connection, payload: dict[str, Any], salt: str | None = None) -> dict[str, Any]:
    s = salt or get_pii_salt()
    idem = payload.get("idempotency_key")
    icd10 = normalize_icd10(payload["diagnosis_code"])
    if not icd10:
        raise ValueError(f"Invalid ICD-10 diagnosis code: {payload['diagnosis_code']!r}")
    admitted_utc = normalize_utc_timestamp(payload.get("admitted_at")) or now_utc_iso()
    eid = payload.get("encounter_id") or f"ENC-LIVE-{uuid.uuid4().hex[:8].upper()}"
    campus = payload["campus_code"]
    lpid = payload["legacy_patient_id"]
    allergies, ok_a = parse_allergies(payload.get("allergies", []))
    orders, ok_o = parse_orders(payload.get("orders", []))
    if not ok_a or not ok_o:
        raise ValueError("Invalid allergies or orders payload")

    with _WRITE_LOCK:
        # Check idempotency key first
        if idem:
            ex = conn.execute("SELECT encounter_id FROM encounters_v2 WHERE idempotency_key = ?", (idem,)).fetchone()
            if ex:
                return get_encounter_v2(conn, ex["encounter_id"]) or {}

        conn.execute("BEGIN IMMEDIATE")
        try:
            mpi_id = _ensure_patient_in_mpi(conn, lpid, s)
            if not mpi_id:
                raise LookupError(f"Patient {lpid} not found")

            # Always mirror to legacy tables so rollback to legacy stays lossless
            conn.execute(
                """
                INSERT INTO legacy_encounters
                (encounter_id, legacy_patient_id, campus_code, diagnosis_code, diagnosis_text, clinical_notes, allergies_json, orders_json, status, admitted_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid, lpid, campus, icd10, payload["diagnosis_text"],
                    payload.get("clinical_notes", ""),
                    json.dumps(allergies, ensure_ascii=False),
                    json.dumps(orders, ensure_ascii=False),
                    payload.get("status", "active"),
                    admitted_utc, admitted_utc,
                ),
            )
            conn.execute(
                """
                INSERT INTO encounters_v2
                (encounter_id, mpi_id, campus_code, current_version, status, admitted_at_utc, updated_at_utc, idempotency_key)
                VALUES (?, ?, ?, 1, ?, ?, ?, ?)
                """,
                (eid, mpi_id, campus, payload.get("status", "active"), admitted_utc, admitted_utc, idem),
            )
            conn.execute(
                """
                INSERT INTO encounter_versions
                (encounter_id, version_no, icd10_code, diagnosis_text, clinical_notes, recorded_at_utc, editor_id, change_reason, idempotency_key)
                VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid, icd10, payload["diagnosis_text"], payload.get("clinical_notes", ""),
                    admitted_utc, payload.get("editor_id", "system"),
                    payload.get("change_reason", "initial"), idem,
                ),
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
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    return get_encounter_v2(conn, eid) or {}


def update_encounter_dual_write(
    conn: sqlite3.Connection,
    encounter_id: str,
    payload: dict[str, Any],
    salt: str | None = None,
) -> dict[str, Any] | None:
    s = salt or get_pii_salt()
    idem = payload.get("idempotency_key")
    icd10 = normalize_icd10(payload["diagnosis_code"])
    if not icd10:
        raise ValueError(f"Invalid ICD-10 diagnosis code: {payload['diagnosis_code']!r}")
    updated_utc = normalize_utc_timestamp(payload.get("updated_at")) or now_utc_iso()

    with _WRITE_LOCK:
        if idem:
            ex_ver = conn.execute(
                "SELECT encounter_id FROM encounter_versions WHERE idempotency_key = ?",
                (idem,),
            ).fetchone()
            if ex_ver:
                return get_encounter_v2(conn, ex_ver["encounter_id"])

        conn.execute("BEGIN IMMEDIATE")
        try:
            leg = conn.execute("SELECT * FROM legacy_encounters WHERE encounter_id = ?", (encounter_id,)).fetchone()
            v2 = conn.execute("SELECT * FROM encounters_v2 WHERE encounter_id = ?", (encounter_id,)).fetchone()
            if not leg and not v2:
                conn.rollback()
                return None

            # Ensure v2 exists if encounter originated before migration
            if not v2 and leg:
                mpi_id = _ensure_patient_in_mpi(conn, leg["legacy_patient_id"], s)
                orig_ts = normalize_utc_timestamp(leg["admitted_at"]) or updated_utc
                orig_icd = normalize_icd10(leg["diagnosis_code"]) or icd10
                conn.execute(
                    """
                    INSERT INTO encounters_v2
                    (encounter_id, mpi_id, campus_code, current_version, status, admitted_at_utc, updated_at_utc)
                    VALUES (?, ?, ?, 1, ?, ?, ?)
                    """,
                    (encounter_id, mpi_id, leg["campus_code"], leg["status"], orig_ts, orig_ts),
                )
                conn.execute(
                    """
                    INSERT INTO encounter_versions
                    (encounter_id, version_no, icd10_code, diagnosis_text, clinical_notes, recorded_at_utc, editor_id, change_reason)
                    VALUES (?, 1, ?, ?, ?, ?, 'legacy-backfill', 'pre-update-snapshot')
                    """,
                    (encounter_id, orig_icd, leg["diagnosis_text"], leg["clinical_notes"], orig_ts),
                )
                v2 = conn.execute("SELECT * FROM encounters_v2 WHERE encounter_id = ?", (encounter_id,)).fetchone()

            new_ver = int(v2["current_version"]) + 1
            new_status = payload.get("status") or v2["status"]
            allergies_in = payload.get("allergies")
            orders_in = payload.get("orders")
            allergies_json = (
                json.dumps(parse_allergies(allergies_in)[0], ensure_ascii=False)
                if allergies_in is not None
                else (leg["allergies_json"] if leg else "[]")
            )
            orders_json = (
                json.dumps(parse_orders(orders_in)[0], ensure_ascii=False)
                if orders_in is not None
                else (leg["orders_json"] if leg else "[]")
            )

            # Append immutable version (NEVER overwrite prior rows)
            conn.execute(
                """
                INSERT INTO encounter_versions
                (encounter_id, version_no, icd10_code, diagnosis_text, clinical_notes, recorded_at_utc, editor_id, change_reason, idempotency_key)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    encounter_id, new_ver, icd10, payload["diagnosis_text"],
                    payload.get("clinical_notes", ""), updated_utc,
                    payload.get("editor_id", "clinician"),
                    payload.get("change_reason", "amendment"), idem,
                ),
            )
            conn.execute(
                """
                UPDATE encounters_v2
                SET current_version = ?, status = ?, updated_at_utc = ?
                WHERE encounter_id = ?
                """,
                (new_ver, new_status, updated_utc, encounter_id),
            )

            if allergies_in is not None:
                al_list, ok_a = parse_allergies(allergies_in)
                if not ok_a:
                    raise ValueError("Invalid allergies payload")
                for al in al_list:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO patient_allergies
                        (mpi_id, encounter_id, substance, severity, reaction, recorded_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (v2["mpi_id"], encounter_id, al["substance"], al["severity"], al["reaction"], updated_utc),
                    )
            if orders_in is not None:
                od_list, ok_o = parse_orders(orders_in)
                if not ok_o:
                    raise ValueError("Invalid orders payload")
                for od in od_list:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO clinical_orders
                        (encounter_id, mpi_id, order_type, item_name, dose, status, ordered_at_utc)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (encounter_id, v2["mpi_id"], od["order_type"], od["item_name"], od["dose"], od["status"], updated_utc),
                    )

            # Mirror latest state back to legacy_encounters so rollback to legacy is lossless
            if leg:
                conn.execute(
                    """
                    UPDATE legacy_encounters
                    SET diagnosis_code = ?, diagnosis_text = ?, clinical_notes = ?,
                        allergies_json = ?, orders_json = ?, status = ?, updated_at = ?
                    WHERE encounter_id = ?
                    """,
                    (
                        icd10, payload["diagnosis_text"], payload.get("clinical_notes", ""),
                        allergies_json, orders_json, new_status, updated_utc, encounter_id,
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    return get_encounter_v2(conn, encounter_id)


def get_encounter_v2(conn: sqlite3.Connection, encounter_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM encounters_v2 WHERE encounter_id = ?", (encounter_id,)).fetchone()
    if not row:
        return None
    latest = conn.execute(
        """
        SELECT version_no, icd10_code, diagnosis_text, clinical_notes, recorded_at_utc, editor_id, change_reason
        FROM encounter_versions
        WHERE encounter_id = ?
        ORDER BY version_no DESC
        LIMIT 1
        """,
        (encounter_id,),
    ).fetchone()
    allergies = conn.execute(
        "SELECT substance, severity, reaction FROM patient_allergies WHERE encounter_id = ? ORDER BY substance",
        (encounter_id,),
    ).fetchall()
    orders = conn.execute(
        "SELECT order_type, item_name, dose, status FROM clinical_orders WHERE encounter_id = ? ORDER BY order_id",
        (encounter_id,),
    ).fetchall()
    attachments = conn.execute(
        "SELECT attachment_id, file_name, mime_type, sha256_digest, migrated_at_utc FROM encounter_attachments_v2 WHERE encounter_id = ? ORDER BY attachment_id",
        (encounter_id,),
    ).fetchall()
    return {
        "encounter_id": row["encounter_id"],
        "mpi_id": row["mpi_id"],
        "campus_code": row["campus_code"],
        "current_version": row["current_version"],
        "status": row["status"],
        "admitted_at_utc": row["admitted_at_utc"],
        "updated_at_utc": row["updated_at_utc"],
        "diagnosis_code": latest["icd10_code"] if latest else None,
        "diagnosis_text": latest["diagnosis_text"] if latest else None,
        "clinical_notes": latest["clinical_notes"] if latest else None,
        "latest_version": dict(latest) if latest else None,
        "allergies": [dict(a) for a in allergies],
        "orders": [dict(o) for o in orders],
        "attachments": [dict(at) for at in attachments],
    }


def get_encounter_versions(conn: sqlite3.Connection, encounter_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT version_id, encounter_id, version_no, icd10_code, diagnosis_text, clinical_notes,
               recorded_at_utc, editor_id, change_reason
        FROM encounter_versions
        WHERE encounter_id = ?
        ORDER BY version_no ASC
        """,
        (encounter_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def clinical_summary_deidentified(conn: sqlite3.Connection) -> dict[str, Any]:
    total_mpi = conn.execute("SELECT COUNT(*) FROM mpi_patients").fetchone()[0]
    total_legacy = conn.execute("SELECT COUNT(*) FROM legacy_patients").fetchone()[0]
    total_enc = conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0]
    total_quar = conn.execute("SELECT COUNT(*) FROM migration_quarantine").fetchone()[0]
    by_campus = [
        dict(r)
        for r in conn.execute(
            "SELECT campus_code, COUNT(*) AS encounter_count FROM encounters_v2 GROUP BY campus_code ORDER BY campus_code"
        ).fetchall()
    ]
    top_dx = [
        dict(r)
        for r in conn.execute(
            """
            SELECT ev.icd10_code, COUNT(*) AS count
            FROM encounters_v2 e
            JOIN encounter_versions ev ON ev.encounter_id = e.encounter_id AND ev.version_no = e.current_version
            GROUP BY ev.icd10_code
            ORDER BY count DESC, ev.icd10_code ASC
            LIMIT 15
            """
        ).fetchall()
    ]
    patients = [
        dict(r)
        for r in conn.execute(
            """
            SELECT p.mpi_id, p.canonical_name, v.phone_masked, v.national_id_masked,
                   COUNT(e.encounter_id) AS encounter_count
            FROM mpi_patients p
            LEFT JOIN patient_pii_vault v ON v.mpi_id = p.mpi_id
            LEFT JOIN encounters_v2 e ON e.mpi_id = p.mpi_id
            GROUP BY p.mpi_id
            ORDER BY p.mpi_id
            LIMIT 100
            """
        ).fetchall()
    ]
    return {
        "source": "v2_deidentified",
        "total_mpi_patients": total_mpi,
        "total_legacy_patients": total_legacy,
        "total_encounters_v2": total_enc,
        "total_quarantined": total_quar,
        "by_campus": by_campus,
        "top_diagnoses": top_dx,
        "patients": patients,
    }


def list_routing_flags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM campus_routing_flags ORDER BY campus_code").fetchall()]


def set_routing_flag(conn: sqlite3.Connection, campus_code: str, read_mode: str, dual_write_enabled: bool) -> dict[str, Any]:
    campus = campus_code.upper()
    if campus not in ("NORTH", "SOUTH", "EAST"):
        raise ValueError(f"Unknown campus: {campus}")
    if read_mode not in ("legacy", "shadow", "v2"):
        raise ValueError(f"Invalid read_mode: {read_mode}")
    now = now_utc_iso()
    conn.execute(
        """
        INSERT INTO campus_routing_flags (campus_code, read_mode, dual_write_enabled, updated_at_utc)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(campus_code) DO UPDATE SET
            read_mode = excluded.read_mode,
            dual_write_enabled = excluded.dual_write_enabled,
            updated_at_utc = excluded.updated_at_utc
        """,
        (campus, read_mode, 1 if dual_write_enabled else 0, now),
    )
    conn.commit()
    return _get_campus_flag(conn, campus)
