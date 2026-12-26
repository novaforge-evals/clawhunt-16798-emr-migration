#!/usr/bin/env bash
set -uo pipefail

# Standard Harbor verifier script.
# Writes final numeric reward (1.0 or 0.0) to /logs/verifier/reward.txt (or --reward path).
# Works both inside a Harbor container (zero args -> /app/workspace + /logs/verifier/reward.txt)
# and locally via --workspace / --report / --reward flags.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ -d "/app/workspace" ]]; then
  TARGET_WS="/app/workspace"
else
  TARGET_WS="$ROOT_DIR/workspace"
fi

REPORT_PATH=""
REWARD_PATH="/logs/verifier/reward.txt"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace) TARGET_WS="$2"; shift 2 ;;
    --report) REPORT_PATH="$2"; shift 2 ;;
    --reward) REWARD_PATH="$2"; shift 2 ;;
    *) shift ;;
  esac
done

PYTHON_BIN="${PYTHON_BIN:-python3}"
START_TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
TMP_OUT="$(mktemp)" || exit 2
trap 'rm -f "$TMP_OUT"' EXIT

EMR_TARGET_WORKSPACE="$TARGET_WS" "$PYTHON_BIN" -m pytest "$SCRIPT_DIR/test_outputs.py" -v --tb=short -o cache_dir=/tmp/pytest_cache >"$TMP_OUT" 2>&1
RC=$?
END_TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

cat "$TMP_OUT"

# Write Harbor reward file (1.0 for full pass, 0.0 otherwise)
reward=0.0
if [[ $RC -eq 0 ]]; then reward=1.0; fi
if ! mkdir -p "$(dirname "$REWARD_PATH")" ||
   ! printf '%s\n' "$reward" > "$REWARD_PATH" ||
   [[ ! -f "$REWARD_PATH" ]] ||
   ! "$PYTHON_BIN" -c 'from pathlib import Path; import sys
sys.exit(Path(sys.argv[1]).read_bytes() != (sys.argv[2] + "\n").encode())' "$REWARD_PATH" "$reward"; then
  echo "Failed to write or validate verifier reward" >&2
  exit 2
fi

if [[ -n "$REPORT_PATH" ]]; then
  mkdir -p "$(dirname "$REPORT_PATH")"
  "$PYTHON_BIN" - "$TMP_OUT" "$REPORT_PATH" "$RC" "$START_TS" "$END_TS" <<'PY'
import json, re, sys
from pathlib import Path

log_text = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
report_path = Path(sys.argv[2])
rc = int(sys.argv[3])
start_ts = sys.argv[4]
end_ts = sys.argv[5]

summary_lines = [ln for ln in log_text.splitlines() if "passed" in ln or "failed" in ln or "error" in ln]
summary = summary_lines[-1] if summary_lines else ""

def _extract(label: str) -> int:
    m = re.search(rf"(\d+)\s+{label}", summary)
    return int(m.group(1)) if m else 0

passed = _extract("passed")
failed = _extract("failed")
errors = _extract("error")
report = {
    "started_at_utc": start_ts,
    "finished_at_utc": end_ts,
    "exit_code": rc,
    "reward": 1.0 if rc == 0 else 0.0,
    "passed_tests": passed,
    "failed_tests": failed,
    "error_tests": errors,
    "status": "PASSED" if rc == 0 else "FAILED",
    "summary_line": [summary],
}
report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
fi

exit "$RC"
