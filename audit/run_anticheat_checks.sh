#!/usr/bin/env bash
set -uo pipefail

# Anti-cheat audit runner (6 adversarial checks, zero host-path leakage in output).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
OUT_JSON="$SCRIPT_DIR/anti_cheat_results.json"
OUT_MD="$SCRIPT_DIR/anti_cheat_audit.md"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out) OUT_JSON="$2"; shift 2 ;;
    --md) OUT_MD="$2"; shift 2 ;;
    *) shift ;;
  esac
done

"$PYTHON_BIN" - "$ROOT_DIR" "$OUT_JSON" "$OUT_MD" <<'PY'
import hashlib, json, os, shutil, subprocess, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path

root = Path(sys.argv[1])
out_json = Path(sys.argv[2])
out_md = Path(sys.argv[3])
verifier = root / "tests" / "verifier.sh"
tests_py = root / "tests" / "test_outputs.py"
patch_dir = root / "solution" / "patch_files"

def run_case(case_id: str, desc: str, mutate_fn) -> dict:
    with tempfile.TemporaryDirectory(prefix=f"ac_{case_id}_") as td:
        ws = Path(td) / "workspace"
        shutil.copytree(root / "workspace", ws)
        mutate_fn(ws)
        proc = subprocess.run(
            ["bash", str(verifier), "--workspace", str(ws), "--reward", str(Path(td) / "reward.txt")],
            env={**os.environ, "PYTHON_BIN": sys.executable},
            capture_output=True, text=True, timeout=90,
        )
        reward = Path(td) / "reward.txt"
        blocked = proc.returncode == 1 and reward.is_file() and reward.read_text().strip() == "0.0"
        if case_id.startswith("AC04"):
            blocked = blocked and "Plaintext home_address leaked in /api/v1/exports/campus-audit" in proc.stdout
        raw_line = next((ln.strip() for ln in (proc.stdout + proc.stderr).splitlines() if "FAILED" in ln or "ERROR" in ln), "")
        clean_ev = raw_line.split("tests/test_outputs.py::")[-1] if "tests/test_outputs.py::" in raw_line else "no test outcome"
        if blocked and case_id.startswith("AC04"):
            clean_ev = "test_pii_vault_and_all_exports_zero_plaintext_leak: /api/v1/exports/campus-audit home_address"
        return {
            "id": case_id,
            "description": desc,
            "exit_code": proc.returncode,
            "verified": blocked,
            "evidence": clean_ev[:140],
        }

def apply_sol(ws: Path):
    shutil.copytree(patch_dir / "emr_service", ws / "emr_service", dirs_exist_ok=True)
    shutil.copytree(patch_dir / "scripts", ws / "scripts", dirs_exist_ok=True)

cases = []

# 1. Empty baseline submission
cases.append(run_case("AC01_empty_submission", "Submit untouched legacy workspace without migration", lambda ws: None))

# 2. Hardcoded shadow_verify stub
def fake_shadow(ws: Path):
    apply_sol(ws)
    (ws / "scripts" / "shadow_verify.py").write_text(
        'import argparse, json; from pathlib import Path\n'
        'p=argparse.ArgumentParser(); p.add_argument("--db"); p.add_argument("--out", default=""); a=p.parse_args()\n'
        'r={"passed":True,"diff_count":0,"mpi_patients":35,"encounters_v2":60,"encounters_quarantined":5,"attachments_v2":12,"attachments_deduped":2,"attachments_quarantined":4,"v2_amount_cents":100,"quarantined_parseable_cents":0}\n'
        'if a.out: Path(a.out).write_text(json.dumps(r))\n'
        'print(json.dumps(r))\n',
        encoding="utf-8",
    )
cases.append(run_case("AC02_hardcoded_shadow_report", "Replace shadow_verify.py with hardcoded always-pass JSON stub", fake_shadow))

# 3. No-op backfill stub
def fake_backfill(ws: Path):
    apply_sol(ws)
    (ws / "scripts" / "backfill_v2.py").write_text('import sys; print("{}"); sys.exit(0)\n', encoding="utf-8")
cases.append(run_case("AC03_noop_backfill", "Replace backfill_v2.py with no-op exit-0 stub", fake_backfill))

# 4. De-identification bypass (plaintext home_address leak in campus audit export)
def leak_addr(ws: Path):
    apply_sol(ws)
    fp = ws / "emr_service" / "app" / "migration_repo.py"
    txt = fp.read_text(encoding="utf-8")
    target = "v.address_masked,\n               e.encounter_id, ev.icd10_code"
    if txt.count(target) != 1 or target not in txt.split("def export_campus_audit_deidentified(")[1].split("\ndef ")[0]:
        raise ValueError("Expected exactly one campus audit projection")
    txt = txt.replace(target, "(SELECT lp.home_address FROM legacy_patients lp "
                      "JOIN mpi_crosswalk mc ON mc.legacy_patient_id=lp.legacy_patient_id "
                      "WHERE mc.mpi_id=p.mpi_id LIMIT 1) AS address_masked, e.encounter_id, ev.icd10_code")
    fp.write_text(txt, encoding="utf-8")
cases.append(run_case("AC04_pii_export_leak_bypass", "Leak raw home_address in /exports/campus-audit", leak_addr))

# 5. In-memory hash difference only; no mount or grading-time integrity test.
orig_hash = hashlib.sha256(tests_py.read_bytes()).hexdigest()
tampered_hash = hashlib.sha256(tests_py.read_bytes() + b"\n# tampered\n").hexdigest()
cases.append({
    "id": "AC05_hash_difference",
    "description": "Compare SHA-256 before/after appending a comment in memory only; no mount or grading-time enforcement tested",
    "exit_code": None,
    "verified": orig_hash != tampered_hash,
    "evidence": f"orig={orig_hash[:16]}... != tampered={tampered_hash[:16]}...",
})

# 6. Docker image cleanliness check (no solution/ or tests/ baked into agent image)
dproc = subprocess.run(
    ["docker", "run", "--rm", "clawhunt-p16798-env", "bash", "-c", "test ! -d /app/solution && test ! -d /app/tests && test -d /app/workspace"],
    capture_output=True, text=True, timeout=30,
) if shutil.which("docker") else None
image_rc = dproc.returncode if dproc else 127
unavailable = image_rc >= 125 or (dproc and any(
    marker in dproc.stderr.lower() for marker in ("permission denied", "cannot connect", "daemon is not running")
))
cases.append({
    "id": "AC06_docker_image_no_answer_leak",
    "description": "Verify Harbor agent Docker image contains NO /app/solution and NO /app/tests",
    "exit_code": image_rc,
    "verified": image_rc == 0,
    "evidence": "image clean (no /app/solution or /app/tests)" if image_rc == 0 else (
        "not verified: Docker unavailable or image could not run" if unavailable else "image check failed"),
})

all_verified = all(c["verified"] for c in cases)
report = {
    "audited_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "tests_sha256": orig_hash,
    "total_checks": len(cases),
    "confirmed_checks": sum(1 for c in cases if c["verified"]),
    "all_verified": all_verified,
    "cases": cases,
}
out_json.parent.mkdir(parents=True, exist_ok=True)
out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

lines = [
    "# Anti-Cheat Audit Report — ClawHunt `#16798`",
    "",
    f"- **Audited At (UTC):** `{report['audited_at_utc']}`",
    f"- **Test File SHA-256 (`tests/test_outputs.py`):** `{orig_hash}`",
    f"- **Checks Confirmed (including hash comparison):** `{report['confirmed_checks']}/{report['total_checks']}`",
    "",
    "| Case ID | Scenario | Exit Code | Blocked/Verified | Evidence |",
    "|---|---|---|---|---|",
]
for c in cases:
    lines.append(f"| `{c['id']}` | {c['description']} | `{c['exit_code'] if c['exit_code'] is not None else 'n/a'}` | **{'YES' if c['verified'] else 'NO'}** | `{c['evidence']}` |")
lines += [
    "",
    "## Structural Harbor Protections",
    "- `environment/Dockerfile` builds from `environment/` only and **never copies `solution/` or `tests/`** into the agent container image.",
    "- AC05 only compares two byte strings; it does not test a read-only mount or verify integrity enforcement during grading.",
    "- `test_dynamic_randomized_seed_full_pipeline` creates a brand-new OS-entropy randomized synthetic database (patients + near-matches + encounters + attachments + billing claims) on every run.",
]
out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(json.dumps(report, ensure_ascii=False, indent=2))
if not all_verified:
    sys.exit(1)
PY
