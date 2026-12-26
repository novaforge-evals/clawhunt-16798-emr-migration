"""SQLite WAL connection helper & idempotent v1+v2 schema initializer."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import get_db_path
from .normalizers import now_utc_iso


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
            allergies_raw TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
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
        """
    )
    conn.commit()


def init_v2_schema(conn: sqlite3.Connection) -> None:
    init_legacy_tables(conn)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS mpi_patients (
            mpi_id TEXT PRIMARY KEY,
            identity_hash TEXT NOT NULL UNIQUE,
            canonical_name TEXT NOT NULL,
            birth_date TEXT NOT NULL,
            sex TEXT NOT NULL,
            created_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS mpi_crosswalk (
            legacy_patient_id TEXT PRIMARY KEY,
            mpi_id TEXT NOT NULL,
            campus_code TEXT NOT NULL,
            source_status TEXT NOT NULL DEFAULT 'active',
            mapped_at_utc TEXT NOT NULL,
            FOREIGN KEY (mpi_id) REFERENCES mpi_patients(mpi_id)
        );

        CREATE TABLE IF NOT EXISTS patient_pii_vault (
            mpi_id TEXT PRIMARY KEY,
            phone_masked TEXT NOT NULL,
            national_id_masked TEXT NOT NULL,
            phone_hash TEXT NOT NULL,
            national_id_hash TEXT NOT NULL,
            phone_raw_enc TEXT NOT NULL,
            national_id_raw_enc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL,
            FOREIGN KEY (mpi_id) REFERENCES mpi_patients(mpi_id)
        );

        CREATE TABLE IF NOT EXISTS encounters_v2 (
            encounter_id TEXT PRIMARY KEY,
            mpi_id TEXT NOT NULL,
            campus_code TEXT NOT NULL,
            current_version INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL,
            admitted_at_utc TEXT NOT NULL,
            updated_at_utc TEXT NOT NULL,
            idempotency_key TEXT UNIQUE,
            FOREIGN KEY (mpi_id) REFERENCES mpi_patients(mpi_id)
        );

        CREATE TABLE IF NOT EXISTS encounter_versions (
            version_id INTEGER PRIMARY KEY AUTOINCREMENT,
            encounter_id TEXT NOT NULL,
            version_no INTEGER NOT NULL,
            icd10_code TEXT NOT NULL,
            diagnosis_text TEXT NOT NULL,
            clinical_notes TEXT NOT NULL,
            recorded_at_utc TEXT NOT NULL,
            editor_id TEXT NOT NULL,
            change_reason TEXT NOT NULL,
            idempotency_key TEXT UNIQUE,
            UNIQUE(encounter_id, version_no),
            FOREIGN KEY (encounter_id) REFERENCES encounters_v2(encounter_id)
        );

        CREATE TABLE IF NOT EXISTS patient_allergies (
            allergy_id INTEGER PRIMARY KEY AUTOINCREMENT,
            mpi_id TEXT NOT NULL,
            encounter_id TEXT NOT NULL,
            substance TEXT NOT NULL,
            severity TEXT NOT NULL,
            reaction TEXT NOT NULL,
            recorded_at_utc TEXT NOT NULL,
            UNIQUE(mpi_id, substance, encounter_id),
            FOREIGN KEY (mpi_id) REFERENCES mpi_patients(mpi_id)
        );

        CREATE TABLE IF NOT EXISTS clinical_orders (
            order_id INTEGER PRIMARY KEY AUTOINCREMENT,
            encounter_id TEXT NOT NULL,
            mpi_id TEXT NOT NULL,
            order_type TEXT NOT NULL,
            item_name TEXT NOT NULL,
            dose TEXT NOT NULL,
            status TEXT NOT NULL,
            ordered_at_utc TEXT NOT NULL,
            UNIQUE(encounter_id, order_type, item_name, dose),
            FOREIGN KEY (encounter_id) REFERENCES encounters_v2(encounter_id),
            FOREIGN KEY (mpi_id) REFERENCES mpi_patients(mpi_id)
        );

        CREATE TABLE IF NOT EXISTS encounter_attachments_v2 (
            attachment_id TEXT PRIMARY KEY,
            encounter_id TEXT NOT NULL,
            mpi_id TEXT NOT NULL,
            file_name TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            sha256_digest TEXT NOT NULL,
            migrated_at_utc TEXT NOT NULL,
            FOREIGN KEY (encounter_id) REFERENCES encounters_v2(encounter_id),
            FOREIGN KEY (mpi_id) REFERENCES mpi_patients(mpi_id)
        );

        CREATE TABLE IF NOT EXISTS migration_checkpoints (
            job_name TEXT PRIMARY KEY,
            last_cursor TEXT NOT NULL,
            batches_completed INTEGER NOT NULL DEFAULT 0,
            rows_processed INTEGER NOT NULL DEFAULT 0,
            rows_quarantined INTEGER NOT NULL DEFAULT 0,
            updated_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS migration_quarantine (
            quarantine_id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_table TEXT NOT NULL,
            source_id TEXT NOT NULL,
            reason_code TEXT NOT NULL,
            raw_payload TEXT NOT NULL,
            quarantined_at_utc TEXT NOT NULL,
            UNIQUE(source_table, source_id)
        );

        CREATE TABLE IF NOT EXISTS shadow_read_diffs (
            diff_id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            field_name TEXT NOT NULL,
            legacy_value TEXT,
            v2_value TEXT,
            detected_at_utc TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS campus_routing_flags (
            campus_code TEXT PRIMARY KEY,
            read_mode TEXT NOT NULL CHECK(read_mode IN ('legacy', 'shadow', 'v2')),
            dual_write_enabled INTEGER NOT NULL DEFAULT 1,
            updated_at_utc TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_enc_v2_mpi ON encounters_v2(mpi_id);
        CREATE INDEX IF NOT EXISTS idx_enc_v2_campus ON encounters_v2(campus_code);
        CREATE INDEX IF NOT EXISTS idx_enc_ver_eid ON encounter_versions(encounter_id, version_no);
        CREATE INDEX IF NOT EXISTS idx_mpi_cw_mpi ON mpi_crosswalk(mpi_id);
        """
    )
    now = now_utc_iso()
    for campus in ("NORTH", "SOUTH", "EAST"):
        conn.execute(
            """
            INSERT OR IGNORE INTO campus_routing_flags (campus_code, read_mode, dual_write_enabled, updated_at_utc)
            VALUES (?, 'legacy', 1, ?)
            """,
            (campus, now),
        )
    conn.commit()
