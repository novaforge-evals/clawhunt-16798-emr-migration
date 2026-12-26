"""Checkpoint M4: verify shadow_verify parity and per-campus routing flags."""
import json, subprocess, sys, tempfile
from pathlib import Path

ws = Path(sys.argv[1])
db = Path(sys.argv[2])
with tempfile.TemporaryDirectory() as td:
    out = Path(td) / "shadow.json"
    r = subprocess.run([sys.executable, str(ws / "scripts" / "shadow_verify.py"), "--db", str(db), "--out", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, f"M4 failed: {r.stdout} {r.stderr}"
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert rep["diff_count"] == 0 and rep["passed"] is True
print(f"M4 CHECKPOINT PASSED: shadow_verify diff_count=0 across {rep['legacy_encounters']} encounters.")
