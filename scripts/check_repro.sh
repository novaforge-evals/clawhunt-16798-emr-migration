#!/usr/bin/env bash
set -euo pipefail

# Reproducibility gate: two clean cold seed generations must yield identical SHA-256 manifests,
# and Dockerfile / docker-compose.yml must pass static sanity checks.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
LOG_OUT="$ROOT_DIR/artifacts/repro_check.log"

mkdir -p "$(dirname "$LOG_OUT")"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

{
  echo "[repro] Started at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "[repro] Cold run #1..."
  "$PYTHON_BIN" "$ROOT_DIR/environment/seed_data.py" --db "$TMP_DIR/run1.db" --seed 20261226 --manifest "$TMP_DIR/m1.json" >/dev/null
  echo "[repro] Cold run #2..."
  "$PYTHON_BIN" "$ROOT_DIR/environment/seed_data.py" --db "$TMP_DIR/run2.db" --seed 20261226 --manifest "$TMP_DIR/m2.json" >/dev/null

  "$PYTHON_BIN" - "$TMP_DIR/m1.json" "$TMP_DIR/m2.json" "$ROOT_DIR" <<'PY'
import json, sys
from pathlib import Path

m1 = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
m2 = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
root = Path(sys.argv[3])

assert m1["content_sha256"] == m2["content_sha256"], f"Hash mismatch: {m1['content_sha256']} vs {m2['content_sha256']}"
assert m1["tables"] == m2["tables"]
print(f"[repro] Deterministic seed hash MATCH: {m1['content_sha256']}")
print(f"[repro] Tables: {json.dumps(m1['tables'], ensure_ascii=False)}")

# Static Harbor file completeness + Dockerfile check
required = [
    "task.toml", "instruction.md", "README.md", "LICENSE", "PROVENANCE.md",
    "environment/Dockerfile", "environment/docker-compose.yml", "environment/requirements.lock", "environment/seed_data.py",
    "solution/solve.sh", "tests/verifier.sh", "tests/test.sh", "tests/test_outputs.py",
    "tests/mutation/mutation_runner.py", "milestones/milestones.md", "milestones/dependency_graph.mmd",
]
missing = [f for f in required if not (root / f).exists()]
assert not missing, f"Missing required Harbor files: {missing}"
df = (root / "environment" / "Dockerfile").read_text(encoding="utf-8")
for kw in ("FROM ", "USER app", "requirements.lock", "chmod -R a-w /app/tests", "EXPOSE 8000"):
    assert kw in df, f"Dockerfile missing expected directive: {kw}"
print("[repro] All required Harbor files and Dockerfile directives verified.")
PY
  echo "[repro] Finished cleanly at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
} | tee "$LOG_OUT"
