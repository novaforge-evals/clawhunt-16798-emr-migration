"""Checkpoint M3: verify 4-table checkpoints, 3-way attachment conservation & integer-cent billing conservation."""
import json, sqlite3, sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

def to_cents(v):
    s = str(v).strip().replace(",", "").lstrip("$").strip()
    try:
        d = Decimal(s)
        return int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) if d >= 0 else None
    except Exception:
        return None

db = Path(sys.argv[1])
conn = sqlite3.connect(str(db))
cp = conn.execute("SELECT COUNT(*) FROM migration_checkpoints").fetchone()[0]
leg_e = conn.execute("SELECT COUNT(*) FROM legacy_encounters").fetchone()[0]
v2_e = conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0]
q_e = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_encounters'").fetchone()[0]
leg_a = conn.execute("SELECT COUNT(*) FROM legacy_attachments").fetchone()[0]
v2_a = conn.execute("SELECT COUNT(*) FROM encounter_attachments_v2").fetchone()[0]
dup_a = conn.execute("SELECT COUNT(*) FROM attachment_dedup_map").fetchone()[0]
q_a = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_attachments'").fetchone()[0]
leg_cents = sum(c for (r,) in conn.execute("SELECT amount_raw FROM legacy_billing_claims").fetchall() if (c := to_cents(r)) is not None)
v2_cents = conn.execute("SELECT COALESCE(SUM(amount_cents),0) FROM billing_claims_v2").fetchone()[0]
q_cents = sum(c for (raw,) in conn.execute("SELECT raw_payload FROM migration_quarantine WHERE source_table='legacy_billing_claims'").fetchall() if (c := to_cents(json.loads(raw).get("amount_raw"))) is not None)
conn.close()
assert cp >= 4, f"M3 failed: expected >=4 checkpoints, got {cp}"
assert v2_e + q_e == leg_e
assert v2_a + dup_a + q_a == leg_a
assert v2_cents + q_cents == leg_cents, f"M3 failed: cents {v2_cents}+{q_cents}!={leg_cents}"
print(f"M3 CHECKPOINT PASSED: enc={v2_e}+{q_e}/{leg_e}, att={v2_a}+{dup_a}+{q_a}/{leg_a}, cents={v2_cents}+{q_cents}=={leg_cents}.")
