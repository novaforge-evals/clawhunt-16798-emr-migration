"""Checkpoint M1: verify 5 legacy + 15 v2 tables and 3 campus routing flags exist."""
import sqlite3, sys
from pathlib import Path

REQUIRED = {
    "legacy_patients", "legacy_patient_merges", "legacy_encounters", "legacy_attachments", "legacy_billing_claims",
    "mpi_patients", "mpi_crosswalk", "patient_pii_vault", "encounters_v2", "encounter_versions",
    "patient_allergies", "clinical_orders", "encounter_attachments_v2", "attachment_dedup_map",
    "billing_claims_v2", "clinical_audit_log", "migration_checkpoints", "migration_quarantine",
    "shadow_read_diffs", "campus_routing_flags",
}
db = Path(sys.argv[1])
conn = sqlite3.connect(str(db))
tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
flags = conn.execute("SELECT COUNT(*) FROM campus_routing_flags").fetchone()[0] if "campus_routing_flags" in tables else 0
conn.close()
missing = sorted(REQUIRED - tables)
assert not missing, f"M1 failed, missing tables: {missing}"
assert flags == 3, f"M1 failed, expected 3 campus routing flags, got {flags}"
print("M1 CHECKPOINT PASSED: 20 tables (5 legacy + 15 v2) + 3 campus routing flags verified.")
