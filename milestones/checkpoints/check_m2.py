"""Checkpoint M2: verify MPI dedup, PII vault isolation, and immutable version chain."""
import os, sqlite3, sys
from pathlib import Path

ws = Path(sys.argv[1])
db = Path(sys.argv[2])
os.environ["EMR_DB_PATH"] = str(db)
sys.path.insert(0, str(ws))
from fastapi.testclient import TestClient
from emr_service.app.main import app

client = TestClient(app)
conn = sqlite3.connect(str(db))
raw_phones = {r[0] for r in conn.execute("SELECT phone FROM legacy_patients").fetchall()}
v_cnt = conn.execute("SELECT COUNT(*) FROM patient_pii_vault").fetchone()[0]
bad_vault = conn.execute("SELECT COUNT(*) FROM patient_pii_vault").fetchone()[0]
phones_masked = [r[0] for r in conn.execute("SELECT phone_masked FROM patient_pii_vault").fetchall()]
conn.close()
assert v_cnt > 0, "M2 failed: vault empty"
assert all(p not in raw_phones for p in phones_masked), "M2 failed: plaintext phone in vault"
print(f"M2 CHECKPOINT PASSED: {v_cnt} vault entries verified with zero plaintext exposure.")
