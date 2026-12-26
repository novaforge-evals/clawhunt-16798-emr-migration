"""Checkpoint M5: run full independent verifier suite and assert exit code 0."""
import os, subprocess, sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
ws = Path(sys.argv[1])
r = subprocess.run(["bash", str(root / "tests" / "verifier.sh"), "--workspace", str(ws)], env={**os.environ, "PYTHON_BIN": sys.executable}, capture_output=True, text=True)
assert r.returncode == 0, f"M5 failed:\n{r.stdout}\n{r.stderr}"
print("M5 CHECKPOINT PASSED: full verifier suite exited 0.")
