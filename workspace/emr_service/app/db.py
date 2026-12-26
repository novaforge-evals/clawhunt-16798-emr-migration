"""SQLite WAL connection helper for the legacy EMR service (5 flat source tables)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import get_db_path


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_legacy_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS legacy_patients (
            legacy_patient_id TEXT PRIMARY KEY,
            synthetic_identity_key TEXT NOT NULL,
            campus_code TEXT NOT NULL,
            full_name TEXT NOT NULL,
            birth_date TEXT NOT NULL,
            sex TEXT NOT NULL,
            phone TEXT NOT NULL,
            national_id TEXT NOT NULL,
            home_address TEXT NOT NULL DEFAULT '',
            allergies_raw TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_patient_merges (
            merge_id TEXT PRIMARY KEY,
            source_legacy_id TEXT NOT NULL,
            target_legacy_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            merged_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_encounters (
            encounter_id TEXT PRIMARY KEY,
            legacy_patient_id TEXT NOT NULL,
            campus_code TEXT NOT NULL,
            diagnosis_code TEXT NOT NULL,
            diagnosis_text TEXT NOT NULL,
            clinical_notes TEXT NOT NULL,
            allergies_json TEXT NOT NULL DEFAULT '[]',
            orders_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'final',
            admitted_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (legacy_patient_id) REFERENCES legacy_patients(legacy_patient_id)
        );

        CREATE TABLE IF NOT EXISTS legacy_attachments (
            attachment_id TEXT PRIMARY KEY,
            encounter_id TEXT NOT NULL,
            file_name TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            sha256_digest TEXT NOT NULL,
            uploaded_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS legacy_billing_claims (
            claim_id TEXT PRIMARY KEY,
            encounter_id TEXT NOT NULL,
            legacy_patient_id TEXT NOT NULL,
            campus_code TEXT NOT NULL,
            diagnosis_code TEXT NOT NULL,
            amount_raw TEXT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'USD',
            status TEXT NOT NULL DEFAULT 'submitted',
            billed_at TEXT NOT NULL
        );
        """
    )
    conn.commit()
