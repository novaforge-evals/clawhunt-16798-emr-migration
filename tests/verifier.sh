#!/usr/bin/env bash
set -uo pipefail

# Independent Harbor grading verifier.
# Usage: bash tests/verifier.sh [--workspace <path>] [--report <json_path>]
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
TARGET_WS="$ROOT_DIR/workspace"
REPORT_PATH=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace) TARGET_WS="$2"; shift 2 ;;
    --report) REPORT_PATH="$2"; shift 2 ;;
    *) shift ;;
  esac
done

PYTHON_BIN="${PYTHON_BIN:-python3}"
START_TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
TMP_OUT="$(mktemp)"

EMR_TARGET_WORKSPACE="$TARGET_WS" "$PYTHON_BIN" -m pytest "$SCRIPT_DIR/test_outputs.py" -v --tb=short >"$TMP_OUT" 2>&1
RC=$?
END_TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

cat "$TMP_OUT"

if [[ -n "$REPORT_PATH" ]]; then
  mkdir -p "$(dirname "$REPORT_PATH")"
  "$PYTHON_BIN" - "$TMP_OUT" "$REPORT_PATH" "$RC" "$TARGET_WS" "$START_TS" "$END_TS" <<'PY'
import json, re, sys
from pathlib import Path

log_text = Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace")
report_path = Path(sys.argv[2])
rc = int(sys.argv[3])
ws = sys.argv[4]
start_ts = sys.argv[5]
end_ts = sys.argv[6]

passed = len(re.findall(r" PASSED", log_text))
failed = len(re.findall(r" FAILED", log_text))
errors = len(re.findall(r" ERROR", log_text))
report = {
    "workspace": ws,
    "started_at_utc": start_ts,
    "finished_at_utc": end_ts,
    "exit_code": rc,
    "passed_tests": passed,
    "failed_tests": failed,
    "error_tests": errors,
    "status": "PASSED" if rc == 0 else "FAILED",
    "summary_line": [ln for ln in log_text.splitlines() if "passed" in ln or "failed" in ln or "error" in ln][-1:] or [""],
}
report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
fi

rm -f "$TMP_OUT"
exit $RC
