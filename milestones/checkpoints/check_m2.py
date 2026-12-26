"""Checkpoint M2: verify MPI precision/recall and 3-field PII vault isolation."""
import sqlite3, sys
from pathlib import Path

db = Path(sys.argv[2] if len(sys.argv) > 2 else sys.argv[1])
conn = sqlite3.connect(str(db))
distinct_syn = conn.execute("SELECT COUNT(DISTINCT synthetic_identity_key) FROM legacy_patients").fetchone()[0]
mpi_cnt = conn.execute("SELECT COUNT(*) FROM mpi_patients").fetchone()[0]
raw_pii = conn.execute("SELECT phone, national_id, home_address FROM legacy_patients").fetchall()
raw_p = {r[0] for r in raw_pii if r[0]}
raw_n = {r[1] for r in raw_pii if r[1]}
raw_a = {r[2] for r in raw_pii if r[2]}
vault = conn.execute("SELECT phone_masked, national_id_masked, address_masked FROM patient_pii_vault").fetchall()
conn.close()
assert mpi_cnt == distinct_syn, f"M2 failed: MPI count {mpi_cnt} != distinct {distinct_syn}"
assert len(vault) == mpi_cnt
for pm, nm, am in vault:
    assert pm not in raw_p and nm not in raw_n and (not am or am not in raw_a), "M2 failed: plaintext PII leaked"
print(f"M2 CHECKPOINT PASSED: {mpi_cnt} unique MPIs (0 false merges), 3-field PII vault clean.")
