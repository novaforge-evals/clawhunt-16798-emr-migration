"""Upgraded v2 EMR repository: MPI strict dedup, 3-field PII vault, allergy safety gate, atomic dual-write, billing & de-identified exports."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from typing import Any

from . import billing_repo, legacy_repo
from .config import get_pii_salt
from .normalizers import (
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
    redact_free_text_pii,
    salted_hash,
)
from .safety import find_allergy_conflicts

_WRITE_LOCK = threading.RLock()


class AllergyConflictError(Exception):
    def __init__(self, conflicts: list[dict[str, str]]):
        self.conflicts = conflicts
        super().__init__(f"Allergy contraindication detected: {conflicts}")


def _mpi_id_from_hash(id_hash: str) -> str:
    return f"MPI-{id_hash[:12].upper()}"


def _ensure_patient_in_mpi(conn: sqlite3.Connection, legacy_patient_id: str, salt: str) -> str | None:
    cw = conn.execute("SELECT mpi_id FROM mpi_crosswalk WHERE legacy_patient_id = ?", (legacy_patient_id,)).fetchone()
    if cw:
        return cw["mpi_id"]
    leg = conn.execute("SELECT * FROM legacy_patients WHERE legacy_patient_id = ?", (legacy_patient_id,)).fetchone()
    if not leg:
        return None
    d = dict(leg)
    id_hash = salted_hash(d["synthetic_identity_key"], salt)
    mpi_id = _mpi_id_from_hash(id_hash)
    now = now_utc_iso()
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


def upsert_patient_dual_write(conn: sqlite3.Connection, payload: dict[str, Any], salt: str | None = None) -> dict[str, Any]:
    s = salt or get_pii_salt()
    now = now_utc_iso()
    lpid = payload["legacy_patient_id"]
    syn_key = payload["synthetic_identity_key"]
    campus = payload["campus_code"]
    home_addr = payload.get("home_address", "")
    created_utc = normalize_utc_timestamp(payload.get("created_at")) or now
    allergies_raw = payload.get("allergies_raw", "[]")
    allergies, _ = parse_allergies(allergies_raw)

    id_hash = salted_hash(syn_key, s)
    mpi_id = _mpi_id_from_hash(id_hash)

    with _WRITE_LOCK:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO legacy_patients
                (legacy_patient_id, synthetic_identity_key, campus_code, full_name, birth_date, sex, phone, national_id, home_address, allergies_raw, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lpid, syn_key, campus, payload["full_name"], payload["birth_date"],
                    payload["sex"], payload["phone"], payload["national_id"], home_addr,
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
                (mpi_id, phone_masked, national_id_masked, address_masked, phone_hash, national_id_hash, address_hash, phone_raw_enc, national_id_raw_enc, address_raw_enc, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mpi_id,
                    mask_phone(payload["phone"]),
                    mask_national_id(payload["national_id"]),
                    mask_address(home_addr),
                    salted_hash(payload["phone"], s),
                    salted_hash(payload["national_id"], s),
                    salted_hash(home_addr, s) if home_addr else "",
                    obfuscate_vault_value(payload["phone"], s),
                    obfuscate_vault_value(payload["national_id"], s),
                    obfuscate_vault_value(home_addr, s) if home_addr else "",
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
    return cw["mpi_id"] if cw else None


def resolve_patient_v2(conn: sqlite3.Connection, id_or_mpi: str) -> dict[str, Any] | None:
    mpi_id = resolve_mpi_id(conn, id_or_mpi)
    if not mpi_id:
        return None
    pat = conn.execute("SELECT * FROM mpi_patients WHERE mpi_id = ?", (mpi_id,)).fetchone()
    if not pat:
        return None
    vault = conn.execute(
        "SELECT phone_masked, national_id_masked, address_masked, phone_hash, national_id_hash, address_hash FROM patient_pii_vault WHERE mpi_id = ?",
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
        "address_masked": vault["address_masked"] if vault else None,
        "phone_hash": vault["phone_hash"] if vault else None,
        "national_id_hash": vault["national_id_hash"] if vault else None,
        "address_hash": vault["address_hash"] if vault else None,
        "linked_legacy_ids": [dict(c) for c in cws],
        "allergies": [dict(a) for a in allergies],
    }


def _check_safety_and_audit(
    conn: sqlite3.Connection,
    mpi_id: str,
    encounter_id: str,
    actor_id: str,
    orders: list[dict[str, str]],
    new_allergies: list[dict[str, str]],
    override_reason: str | None,
    recorded_utc: str,
    legacy_patient_id: str | None = None,
) -> None:
    if not any(order["order_type"] == "medication" for order in orders):
        return
    existing_al = [
        dict(r)
        for r in conn.execute(
            "SELECT substance, severity, reaction FROM patient_allergies WHERE mpi_id = ?",
            (mpi_id,),
        ).fetchall()
    ]
    combined = existing_al + list(new_allergies)
    # A crosswalk is incomplete during backfill. Anchor to the actual write's
    # legacy patient, including siblings whose MPI has not yet been materialized.
    profiles = conn.execute(
        """
        SELECT legacy_patient_id, allergies_raw, phone, national_id, home_address
        FROM legacy_patients WHERE synthetic_identity_key IN (
            SELECT synthetic_identity_key FROM legacy_patients WHERE legacy_patient_id = ?
            UNION
            SELECT p.synthetic_identity_key FROM legacy_patients p
            JOIN mpi_crosswalk c USING (legacy_patient_id)
            WHERE ? IS NULL AND c.mpi_id = ?
        )
        """,
        (legacy_patient_id, legacy_patient_id, mpi_id),
    ).fetchall()
    for profile in profiles:
        combined.extend(parse_allergies(profile["allergies_raw"])[0])
        history = conn.execute(
            "SELECT allergies_json FROM legacy_encounters WHERE legacy_patient_id = ?",
            (profile["legacy_patient_id"],),
        )
        for row in history:
            combined.extend(parse_allergies(row["allergies_json"])[0])
    distinct = {a["substance"].casefold(): a for a in combined}
    conflicts = find_allergy_conflicts(orders, list(distinct.values()))
    if not conflicts:
        return
    reason = (override_reason or "").strip()
    if not reason:
        raise AllergyConflictError(conflicts)
    known_pii = [p[k] for p in profiles for k in ("phone", "national_id", "home_address") if p[k]]

    def scrub(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: scrub(item) for key, item in value.items()}
        if isinstance(value, list):
            return [scrub(item) for item in value]
        if isinstance(value, str):
            return redact_free_text_pii(value, known_pii)
        return value

    details = scrub({"override_reason": reason, "conflicts": conflicts})
    conn.execute(
        """
        INSERT INTO clinical_audit_log
        (actor_id, mpi_id, encounter_id, action, details_json, recorded_at_utc)
        VALUES (?, ?, ?, 'ALLERGY_OVERRIDE', ?, ?)
        """,
        (
            scrub(actor_id),
            mpi_id,
            encounter_id,
            json.dumps(details, ensure_ascii=False),
            recorded_utc,
        ),
    )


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
        if idem:
            ex = conn.execute("SELECT encounter_id FROM encounters_v2 WHERE idempotency_key = ?", (idem,)).fetchone()
            if ex:
                return get_encounter_v2(conn, ex["encounter_id"]) or {}

        conn.execute("BEGIN IMMEDIATE")
        try:
            mpi_id = _ensure_patient_in_mpi(conn, lpid, s)
            if not mpi_id:
                raise LookupError(f"Patient {lpid} not found")

            # Cross-campus allergy–medication safety check (raises 409 if no override_reason)
            _check_safety_and_audit(
                conn, mpi_id, eid, payload.get("editor_id", "system"),
                orders, allergies, payload.get("override_reason"), admitted_utc, lpid,
            )

            # Mirror to legacy tables for lossless rollback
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

            allergies_in = payload.get("allergies")
            orders_in = payload.get("orders")
            al_list: list[dict[str, str]] = []
            od_list: list[dict[str, str]] = []
            if allergies_in is not None:
                al_list, ok_a = parse_allergies(allergies_in)
                if not ok_a:
                    raise ValueError("Invalid allergies payload")
            if orders_in is not None:
                od_list, ok_o = parse_orders(orders_in)
                if not ok_o:
                    raise ValueError("Invalid orders payload")

            _check_safety_and_audit(
                conn, v2["mpi_id"], encounter_id, payload.get("editor_id", "clinician"),
                od_list, al_list, payload.get("override_reason"), updated_utc,
                leg["legacy_patient_id"] if leg else None,
            )

            new_ver = int(v2["current_version"]) + 1
            new_status = payload.get("status") or v2["status"]
            allergies_json = json.dumps(al_list, ensure_ascii=False) if allergies_in is not None else (leg["allergies_json"] if leg else "[]")
            orders_json = json.dumps(od_list, ensure_ascii=False) if orders_in is not None else (leg["orders_json"] if leg else "[]")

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
                "UPDATE encounters_v2 SET current_version = ?, status = ?, updated_at_utc = ? WHERE encounter_id = ?",
                (new_ver, new_status, updated_utc, encounter_id),
            )
            for al in al_list:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO patient_allergies
                    (mpi_id, encounter_id, substance, severity, reaction, recorded_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (v2["mpi_id"], encounter_id, al["substance"], al["severity"], al["reaction"], updated_utc),
                )
            for od in od_list:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO clinical_orders
                    (encounter_id, mpi_id, order_type, item_name, dose, status, ordered_at_utc)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (encounter_id, v2["mpi_id"], od["order_type"], od["item_name"], od["dose"], od["status"], updated_utc),
                )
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
        FROM encounter_versions WHERE encounter_id = ? ORDER BY version_no DESC LIMIT 1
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
    return [
        dict(r)
        for r in conn.execute(
            """
            SELECT version_id, encounter_id, version_no, icd10_code, diagnosis_text, clinical_notes,
                   recorded_at_utc, editor_id, change_reason
            FROM encounter_versions WHERE encounter_id = ? ORDER BY version_no ASC
            """,
            (encounter_id,),
        ).fetchall()
    ]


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
            GROUP BY ev.icd10_code ORDER BY count DESC, ev.icd10_code ASC LIMIT 15
            """
        ).fetchall()
    ]
    patients = [
        dict(r)
        for r in conn.execute(
            """
            SELECT p.mpi_id, p.canonical_name, v.phone_masked, v.national_id_masked, v.address_masked,
                   COUNT(e.encounter_id) AS encounter_count
            FROM mpi_patients p
            LEFT JOIN patient_pii_vault v ON v.mpi_id = p.mpi_id
            LEFT JOIN encounters_v2 e ON e.mpi_id = p.mpi_id
            GROUP BY p.mpi_id ORDER BY p.mpi_id LIMIT 100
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


def export_campus_audit_deidentified(conn: sqlite3.Connection, campus_code: str, limit: int = 100) -> dict[str, Any]:
    campus = campus_code.upper()
    rows = conn.execute(
        """
        SELECT p.mpi_id, p.canonical_name, v.phone_masked, v.national_id_masked, v.address_masked,
               e.encounter_id, ev.icd10_code, e.admitted_at_utc
        FROM encounters_v2 e
        JOIN mpi_patients p ON p.mpi_id = e.mpi_id
        LEFT JOIN patient_pii_vault v ON v.mpi_id = p.mpi_id
        JOIN encounter_versions ev ON ev.encounter_id = e.encounter_id AND ev.version_no = e.current_version
        WHERE e.campus_code = ?
        ORDER BY e.encounter_id LIMIT ?
        """,
        (campus, limit),
    ).fetchall()
    return {
        "source": "v2_deidentified_audit_export",
        "campus_code": campus,
        "records": [dict(r) for r in rows],
    }


def get_billing_summary_v2(conn: sqlite3.Connection) -> dict[str, Any]:
    total_cnt, total_cents = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM billing_claims_v2"
    ).fetchone()
    by_campus = [
        dict(r)
        for r in conn.execute(
            "SELECT campus_code, COUNT(*) AS claim_count, COALESCE(SUM(amount_cents), 0) AS total_cents FROM billing_claims_v2 GROUP BY campus_code ORDER BY campus_code"
        ).fetchall()
    ]
    return {
        "source": "v2_integer_cents",
        "claim_count": total_cnt,
        "total_cents": total_cents,
        "by_campus": by_campus,
    }


def list_routing_flags(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM campus_routing_flags ORDER BY campus_code").fetchall()]


def _has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        is not None
    )


def set_routing_flag(conn: sqlite3.Connection, campus_code: str, read_mode: str, dual_write_enabled: bool) -> dict[str, Any]:
    campus = campus_code.upper()
    if campus not in ("NORTH", "SOUTH", "EAST"):
        raise ValueError(f"Unknown campus: {campus}")
    if read_mode not in ("legacy", "shadow", "v2"):
        raise ValueError(f"Invalid read_mode: {read_mode}")
    if not _has_table(conn, "campus_routing_flags"):
        from .db import init_v2_schema
        init_v2_schema(conn)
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
    row = conn.execute("SELECT * FROM campus_routing_flags WHERE campus_code = ?", (campus,)).fetchone()
    return dict(row)


def get_campus_read_mode(conn: sqlite3.Connection, campus_code: str | None) -> str:
    if not campus_code or not _has_table(conn, "campus_routing_flags"):
        return "legacy"
    row = conn.execute(
        "SELECT read_mode FROM campus_routing_flags WHERE campus_code = ?",
        (campus_code.upper(),),
    ).fetchone()
    if row and row["read_mode"] in ("legacy", "shadow", "v2"):
        return row["read_mode"]
    return "legacy"


def _format_legacy_patient(
    leg: dict[str, Any],
    mpi_id: str,
    read_source: str,
) -> dict[str, Any]:
    allergies, _ = parse_allergies(leg.get("allergies_raw"))
    home_addr = leg.get("home_address", "")
    return {
        "legacy_patient_id": leg["legacy_patient_id"],
        "mpi_id": mpi_id,
        "campus_code": leg["campus_code"],
        "full_name": leg["full_name"],
        "birth_date": leg["birth_date"],
        "sex": leg["sex"],
        "created_at": leg["created_at"],
        "phone_masked": mask_phone(leg["phone"]),
        "national_id_masked": mask_national_id(leg["national_id"]),
        "address_masked": mask_address(home_addr),
        "allergies": allergies,
        "read_source": read_source,
    }


def _format_legacy_encounter(
    conn: sqlite3.Connection, leg: dict[str, Any], mpi_id: str | None, read_source: str,
) -> dict[str, Any]:
    return {
        **leg,
        "mpi_id": mpi_id,
        "attachments": legacy_repo.list_attachments_for_encounter(conn, leg["encounter_id"]),
        "allergies": parse_allergies(leg["allergies_json"])[0],
        "orders": parse_orders(leg["orders_json"])[0],
        "read_source": read_source,
    }


# The v2 lookup table is needed for campus discovery only for v2-only rows.
_SOURCES = {
    "patient": ("legacy_patients", "mpi_crosswalk", "legacy_patient_id"),
    "encounter": ("legacy_encounters", "encounters_v2", "encounter_id"),
    "billing_claim": ("legacy_billing_claims", "billing_claims_v2", "claim_id"),
}


def legacy_mpi(conn: sqlite3.Connection, leg: dict, salt: str) -> str | None:
    patient = leg if "synthetic_identity_key" in leg else legacy_repo.get_patient(conn, leg["legacy_patient_id"])
    return _mpi_id_from_hash(salted_hash(patient["synthetic_identity_key"], salt)) if patient else None


def parity_diffs(conn, entity, leg, v2, mpi_id, salt):
    """Compare present rows using the same canonical fields online and offline."""
    expected = {"mpi_id": mpi_id}
    actual = dict(v2)
    if entity == "patient":
        expected.update(
            identity_hash=salted_hash(leg["synthetic_identity_key"], salt),
            canonical_name=leg["full_name"], birth_date=leg["birth_date"], sex=leg["sex"],
        )
        expected["linked"] = sorted(tuple(r) for r in conn.execute(
            "SELECT legacy_patient_id, campus_code FROM legacy_patients WHERE synthetic_identity_key=?",
            (leg["synthetic_identity_key"],),
        ))
        actual["linked"] = sorted((r["legacy_patient_id"], r["campus_code"]) for r in v2["linked_legacy_ids"])
    else:
        expected.update(campus_code=leg["campus_code"], status=leg["status"],
                        icd10_code=normalize_icd10(leg["diagnosis_code"]))
        if entity == "encounter":
            admitted = normalize_utc_timestamp(leg["admitted_at"])
            latest = v2["latest_version"]
            expected.update(admitted_at_utc=admitted,
                            updated_at_utc=normalize_utc_timestamp(leg["updated_at"]) or admitted,
                            current_version=latest["version_no"] if latest else None)
            actual["icd10_code"] = latest["icd10_code"] if latest else None
            if not latest or latest["version_no"] != v2["current_version"]:
                current = conn.execute(
                    "SELECT 1 FROM encounter_versions WHERE encounter_id=? AND version_no=?",
                    (leg["encounter_id"], v2["current_version"]),
                ).fetchone()
                if not current:
                    yield "missing_version", "present", "missing"
        else:
            expected.update(amount_cents=parse_amount_cents(leg["amount_raw"]),
                            encounter_id=leg["encounter_id"], currency=leg["currency"],
                            billed_at_utc=normalize_utc_timestamp(leg["billed_at"]))
            linked = conn.execute("SELECT mpi_id FROM encounters_v2 WHERE encounter_id=?",
                                  (v2["encounter_id"],)).fetchone()
            expected["linked"] = (leg["encounter_id"], mpi_id)
            actual["linked"] = (v2["encounter_id"], linked["mpi_id"] if linked else None)

    for field, value in expected.items():
        if value != actual[field]:
            # Do not copy free text or demographics into the diagnostic log.
            if field in {"canonical_name", "birth_date", "sex", "identity_hash", "linked"}:
                yield field, "expected", "different"
            else:
                yield field, str(value), str(actual[field])


def _record_online_diffs(conn, entity, key, leg, v2, mpi_id, salt):
    if not leg:
        changes = [("missing_legacy", "missing", "present")]
    elif not v2:
        quarantined = conn.execute(
            "SELECT 1 FROM migration_quarantine WHERE source_table=? AND source_id=?",
            (_SOURCES[entity][0], key),
        ).fetchone()
        state = "quarantined" if quarantined else "missing_v2"
        changes = [(state, "present", state)]
    else:
        changes = list(parity_diffs(conn, entity, leg, v2, mpi_id, salt))
    if changes:
        now = now_utc_iso()
        conn.executemany(
            """INSERT INTO shadow_read_diffs
               (entity_type, entity_id, field_name, legacy_value, v2_value, detected_at_utc)
               VALUES (?, ?, ?, ?, ?, ?)""",
            [(f"online:{entity}", key, field, old, new, now) for field, old, new in changes],
        )
        conn.commit()


def _read_routed(conn, entity, key, leg, salt):
    _, table, pk = _SOURCES[entity]
    if leg:
        campus = leg["campus_code"]
    else:
        if not _has_table(conn, table):
            return None
        row = conn.execute(f"SELECT campus_code FROM {table} WHERE {pk}=?", (key,)).fetchone()
        if not row:
            return None
        campus = row["campus_code"]
    mode = get_campus_read_mode(conn, campus)

    v2 = None
    if mode != "legacy" or not leg:
        if entity == "patient":
            link = conn.execute("SELECT mpi_id FROM mpi_crosswalk WHERE legacy_patient_id=?", (key,)).fetchone()
            v2 = resolve_patient_v2(conn, link["mpi_id"]) if link else None
            if v2:
                v2["legacy_patient_id"] = key
        elif entity == "encounter":
            v2 = get_encounter_v2(conn, key)
        else:
            row = conn.execute("SELECT * FROM billing_claims_v2 WHERE claim_id=?", (key,)).fetchone()
            v2 = dict(row) if row else None
    if mode == "v2" and v2:
        return {**v2, "read_source": "v2"}
    if not leg and not v2:
        return None

    mpi_id = legacy_mpi(conn, leg, salt) if leg else None
    if mode == "shadow":
        _record_online_diffs(conn, entity, key, leg, v2, mpi_id, salt)
    if not leg:
        return {**v2, "read_source": "v2_fallback"}
    source = "legacy_fallback" if mode == "v2" else mode
    if entity == "patient":
        return _format_legacy_patient(leg, mpi_id, source)
    if entity == "encounter":
        return _format_legacy_encounter(conn, leg, mpi_id, source)
    return {**leg, "mpi_id": mpi_id, "read_source": source}


def read_patient_routed(conn: sqlite3.Connection, legacy_patient_id: str, salt: str | None = None) -> dict | None:
    return _read_routed(conn, "patient", legacy_patient_id, legacy_repo.get_patient(conn, legacy_patient_id),
                        salt or get_pii_salt())


def read_encounter_routed(conn: sqlite3.Connection, encounter_id: str, salt: str | None = None) -> dict | None:
    return _read_routed(conn, "encounter", encounter_id, legacy_repo.get_encounter(conn, encounter_id),
                        salt or get_pii_salt())


def read_billing_claim_routed(conn: sqlite3.Connection, claim_id: str, salt: str | None = None) -> dict | None:
    return _read_routed(conn, "billing_claim", claim_id, billing_repo.get_claim_legacy(conn, claim_id),
                        salt or get_pii_salt())
