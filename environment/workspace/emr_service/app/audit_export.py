"""Legacy campus audit export helper (intentionally leaks plaintext synthetic PII)."""
from __future__ import annotations

import sqlite3
from typing import Any


def export_campus_audit_legacy(conn: sqlite3.Connection, campus_code: str, limit: int = 100) -> dict[str, Any]:
    campus = campus_code.upper()
    rows = conn.execute(
        """
        SELECT p.legacy_patient_id, p.full_name, p.phone, p.national_id, p.home_address,
               e.encounter_id, e.diagnosis_code, e.admitted_at
        FROM legacy_encounters e
        JOIN legacy_patients p ON p.legacy_patient_id = e.legacy_patient_id
        WHERE e.campus_code = ?
        ORDER BY e.encounter_id
        LIMIT ?
        """,
        (campus, limit),
    ).fetchall()
    return {
        "source": "legacy_audit_export",
        "campus_code": campus,
        "records": [dict(r) for r in rows],
    }
