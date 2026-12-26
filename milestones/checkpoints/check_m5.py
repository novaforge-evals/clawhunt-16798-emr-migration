"""Checkpoint M5: run full independent verifier suite and assert exit code 0."""
import os, subprocess, sys, tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[2]
ws = Path(sys.argv[1])
with tempfile.TemporaryDirectory() as tmp:
    reward = Path(tmp) / "reward.txt"
    r = subprocess.run(
        ["bash", str(root / "tests" / "verifier.sh"), "--workspace", str(ws), "--reward", str(reward)],
        env={**os.environ, "PYTHON_BIN": sys.executable}, capture_output=True, text=True,
    )
    assert r.returncode == 0, f"M5 failed:\n{r.stdout}\n{r.stderr}"
    assert reward.read_text().strip() == "1.0"
print("M5 CHECKPOINT PASSED: full verifier suite exited 0, reward 1.0.")
