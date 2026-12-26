"""Legacy flat-table repository (intentionally exhibits migration deficiencies)."""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_patient(conn: sqlite3.Connection, legacy_patient_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM legacy_patients WHERE legacy_patient_id = ?",
        (legacy_patient_id,),
    ).fetchone()
    return dict(row) if row else None


def create_patient(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    conn.execute(
        """
        INSERT INTO legacy_patients
        (legacy_patient_id, synthetic_identity_key, campus_code, full_name, birth_date, sex, phone, national_id, home_address, allergies_raw, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            payload["legacy_patient_id"],
            payload["synthetic_identity_key"],
            payload["campus_code"],
            payload["full_name"],
            payload["birth_date"],
            payload["sex"],
            payload["phone"],
            payload["national_id"],
            payload.get("home_address", ""),
            payload.get("allergies_raw", "[]"),
            payload.get("created_at") or _now_iso(),
        ),
    )
    conn.commit()
    return get_patient(conn, payload["legacy_patient_id"]) or {}


def list_patient_merges(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM legacy_patient_merges ORDER BY merge_id").fetchall()
    return [dict(r) for r in rows]


def get_encounter(conn: sqlite3.Connection, encounter_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM legacy_encounters WHERE encounter_id = ?",
        (encounter_id,),
    ).fetchone()
    return dict(row) if row else None


def list_attachments_for_encounter(conn: sqlite3.Connection, encounter_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM legacy_attachments WHERE encounter_id = ? ORDER BY attachment_id",
        (encounter_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def create_encounter(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    eid = payload.get("encounter_id") or f"ENC-LIVE-{uuid.uuid4().hex[:8].upper()}"
    ts = payload.get("admitted_at") or _now_iso()
    conn.execute(
        """
        INSERT INTO legacy_encounters
        (encounter_id, legacy_patient_id, campus_code, diagnosis_code, diagnosis_text, clinical_notes, allergies_json, orders_json, status, admitted_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            eid,
            payload["legacy_patient_id"],
            payload["campus_code"],
            payload["diagnosis_code"],
            payload["diagnosis_text"],
            payload.get("clinical_notes", ""),
            json.dumps(payload.get("allergies", []), ensure_ascii=False),
            json.dumps(payload.get("orders", []), ensure_ascii=False),
            payload.get("status", "active"),
            ts,
            ts,
        ),
    )
    conn.commit()
    return get_encounter(conn, eid) or {}


def update_encounter_inplace(conn: sqlite3.Connection, encounter_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    existing = get_encounter(conn, encounter_id)
    if not existing:
        return None
    # Deficiency: overwrites historical record in place with no immutable version chain
    allergies_json = (
        json.dumps(payload["allergies"], ensure_ascii=False)
        if payload.get("allergies") is not None
        else existing["allergies_json"]
    )
    orders_json = (
        json.dumps(payload["orders"], ensure_ascii=False)
        if payload.get("orders") is not None
        else existing["orders_json"]
    )
    conn.execute(
        """
        UPDATE legacy_encounters
        SET diagnosis_code = ?, diagnosis_text = ?, clinical_notes = ?,
            allergies_json = ?, orders_json = ?, status = ?, updated_at = ?
        WHERE encounter_id = ?
        """,
        (
            payload["diagnosis_code"],
            payload["diagnosis_text"],
            payload.get("clinical_notes", ""),
            allergies_json,
            orders_json,
            payload.get("status") or existing["status"],
            payload.get("updated_at") or _now_iso(),
            encounter_id,
        ),
    )
    conn.commit()
    return get_encounter(conn, encounter_id)


def clinical_summary_legacy(conn: sqlite3.Connection) -> dict[str, Any]:
    # Deficiency: leaks raw plaintext phone, national_id, and home_address
    rows = conn.execute(
        """
        SELECT p.legacy_patient_id, p.campus_code, p.full_name, p.phone, p.national_id, p.home_address,
               COUNT(e.encounter_id) AS encounter_count
        FROM legacy_patients p
        LEFT JOIN legacy_encounters e ON e.legacy_patient_id = p.legacy_patient_id
        GROUP BY p.legacy_patient_id
        ORDER BY p.legacy_patient_id
        LIMIT 100
        """
    ).fetchall()
    total_patients = conn.execute("SELECT COUNT(*) FROM legacy_patients").fetchone()[0]
    total_encounters = conn.execute("SELECT COUNT(*) FROM legacy_encounters").fetchone()[0]
    return {
        "source": "legacy",
        "total_patients": total_patients,
        "total_encounters": total_encounters,
        "patients": [dict(r) for r in rows],
    }
