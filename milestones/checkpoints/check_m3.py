"""Checkpoint M3: verify resumable checkpoints and zero silent drops conservation."""
import sqlite3, sys
from pathlib import Path

db = Path(sys.argv[1])
conn = sqlite3.connect(str(db))
leg_e = conn.execute("SELECT COUNT(*) FROM legacy_encounters").fetchone()[0]
v2_e = conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0]
q_e = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_encounters'").fetchone()[0]
leg_a = conn.execute("SELECT COUNT(*) FROM legacy_attachments").fetchone()[0]
v2_a = conn.execute("SELECT COUNT(*) FROM encounter_attachments_v2").fetchone()[0]
q_a = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_attachments'").fetchone()[0]
cp = conn.execute("SELECT COUNT(*) FROM migration_checkpoints").fetchone()[0]
conn.close()
assert cp >= 3, f"M3 failed: expected >=3 checkpoints, got {cp}"
assert v2_e + q_e == leg_e, f"M3 failed: encounter conservation {v2_e}+{q_e}!={leg_e}"
assert v2_a + q_a == leg_a, f"M3 failed: attachment conservation {v2_a}+{q_a}!={leg_a}"
print(f"M3 CHECKPOINT PASSED: enc={v2_e}+{q_e}/{leg_e}, att={v2_a}+{q_a}/{leg_a}, checkpoints={cp}.")
