#!/usr/bin/env bash
set -euo pipefail

# Harbor Oracle reference solution applier (idempotent).
# Works both inside a Harbor container (defaults to /app/workspace & /app/data/emr.db)
# and locally via --workspace / --db flags.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ -d "/app/workspace" ]]; then
  TARGET_WS="/app/workspace"
else
  TARGET_WS="$ROOT_DIR/workspace"
fi

if [[ -f "/app/data/emr.db" ]]; then
  DB_PATH="${EMR_DB_PATH:-/app/data/emr.db}"
else
  DB_PATH="${EMR_DB_PATH:-$ROOT_DIR/data/emr.db}"
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace) TARGET_WS="$2"; shift 2 ;;
    --db) DB_PATH="$2"; shift 2 ;;
    *) shift ;;
  esac
done

PYTHON_BIN="${PYTHON_BIN:-python3}"

echo "[solve.sh] Applying reference patch_files to: $TARGET_WS"
cp -R "$SCRIPT_DIR/patch_files/emr_service" "$TARGET_WS/"
cp -R "$SCRIPT_DIR/patch_files/scripts" "$TARGET_WS/"

if [[ -f "$DB_PATH" ]]; then
  echo "[solve.sh] Running resumable backfill (all stages) on $DB_PATH"
  EMR_DB_PATH="$DB_PATH" "$PYTHON_BIN" "$TARGET_WS/scripts/backfill_v2.py" --db "$DB_PATH" --batch-size 250 --resume --stage all
  echo "[solve.sh] Running shadow-read verification on $DB_PATH"
  EMR_DB_PATH="$DB_PATH" "$PYTHON_BIN" "$TARGET_WS/scripts/shadow_verify.py" --db "$DB_PATH"
  echo "[solve.sh] Cutting over campus routing flags to v2 (dual-write kept enabled for lossless rollback)"
  EMR_DB_PATH="$DB_PATH" "$PYTHON_BIN" - <<PY
import sys
sys.path.insert(0, "$TARGET_WS")
from emr_service.app.db import get_connection, init_v2_schema
from emr_service.app.migration_repo import set_routing_flag
conn = get_connection("$DB_PATH")
init_v2_schema(conn)
for c in ("NORTH", "SOUTH", "EAST"):
    set_routing_flag(conn, c, "v2", True)
conn.close()
print("[solve.sh] All campuses cut over to v2 with dual_write_enabled=1")
PY
fi

echo "[solve.sh] Reference solution applied cleanly."
