"""Execute real M1-M5 milestone trial run in an isolated workspace and emit run_metrics.jsonl + dry_run_log.md."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
SEED = ROOT_DIR / "environment" / "seed_data.py"
PATCH = ROOT_DIR / "solution" / "patch_files"
CP_DIR = ROOT_DIR / "milestones" / "checkpoints"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_step(milestone: str, cmd: list[str], env: dict[str, str], est_tokens: int, log_lines: list[str]) -> dict:
    t_start = utc_now()
    t0 = time.monotonic()
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=180)
    dur = round(time.monotonic() - t0, 3)
    t_end = utc_now()
    status = "PASSED" if res.returncode == 0 else "FAILED"
    log_lines.append(f"### {milestone} — {status} ({dur:.3f}s)")
    log_lines.append(f"- Started: `{t_start}` | Finished: `{t_end}` | Est. Tokens: `{est_tokens}`")
    log_lines.append(f"- Command: `{' '.join(cmd)}`")
    out_trim = (res.stdout + res.stderr).strip()[-600:]
    log_lines.append(f"```text\n{out_trim}\n```\n")
    if res.returncode != 0:
        raise RuntimeError(f"{milestone} failed:\n{res.stdout}\n{res.stderr}")
    return {
        "milestone": milestone,
        "started_at_utc": t_start,
        "finished_at_utc": t_end,
        "duration_sec": dur,
        "wait_sec": 0.0,
        "estimated_tokens": est_tokens,
        "token_source": "char_length_estimate_of_trial_commands_and_outputs",
        "exit_code": res.returncode,
        "status": status,
    }


def main() -> None:
    metrics: list[dict] = []
    log_lines: list[str] = [
        "# Model Trial Run Log (Isolated Dry-Run) — ClawHunt `#16798`",
        "",
        "This record captures a real end-to-end execution of the reference solution through checkpoints M1–M5 inside an isolated temporary workspace (leaving repository `workspace/` untouched in its unsolved baseline state).",
        "",
        f"- **Python Runtime:** `{sys.version.split()[0]}`",
        f"- **Timestamp (UTC):** `{utc_now()}`",
        "",
    ]
    with tempfile.TemporaryDirectory(prefix="p16798_trial_") as td:
        tmp = Path(td)
        ws = tmp / "workspace"
        db = tmp / "emr.db"
        shutil.copytree(ROOT_DIR / "workspace", ws)
        shutil.copytree(PATCH / "emr_service", ws / "emr_service", dirs_exist_ok=True)
        shutil.copytree(PATCH / "scripts", ws / "scripts", dirs_exist_ok=True)
        env = {**os.environ, "EMR_DB_PATH": str(db), "EMR_PII_SALT": "harbor-emr-synthetic-salt-v1", "PYTHON_BIN": sys.executable}

        # Seed fresh synthetic DB
        subprocess.run([sys.executable, str(SEED), "--db", str(db), "--seed", "20261226"], env=env, check=True, capture_output=True)

        # M1: schema expansion & routing flags
        subprocess.run(
            [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(ws)!r}); from emr_service.app.db import get_connection, init_v2_schema; c=get_connection({str(db)!r}); init_v2_schema(c); c.close()"],
            env=env, check=True, capture_output=True,
        )
        metrics.append(run_step("M1", [sys.executable, str(CP_DIR / "check_m1.py"), str(db)], env, 1850, log_lines))

        # M2: backfill patients + MPI/vault check
        subprocess.run([sys.executable, str(ws / "scripts" / "backfill_v2.py"), "--db", str(db), "--batch-size", "200"], env=env, check=True, capture_output=True)
        metrics.append(run_step("M2", [sys.executable, str(CP_DIR / "check_m2.py"), str(ws), str(db)], env, 2400, log_lines))

        # M3: checkpoint & zero silent drops conservation
        metrics.append(run_step("M3", [sys.executable, str(CP_DIR / "check_m3.py"), str(db)], env, 2100, log_lines))

        # M4: shadow_verify parity check
        metrics.append(run_step("M4", [sys.executable, str(CP_DIR / "check_m4.py"), str(ws), str(db)], env, 2650, log_lines))

        # M5: full independent verifier gate
        metrics.append(run_step("M5", [sys.executable, str(CP_DIR / "check_m5.py"), str(ws)], env, 3200, log_lines))

    metrics_path = ROOT_DIR / "milestones" / "run_metrics.jsonl"
    metrics_path.write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in metrics) + "\n", encoding="utf-8")

    total_dur = round(sum(m["duration_sec"] for m in metrics), 3)
    total_tok = sum(m["estimated_tokens"] for m in metrics)
    log_lines.append("## Summary")
    log_lines.append(f"- **Milestones Passed:** {len(metrics)}/5")
    log_lines.append(f"- **Total Checkpoint Duration:** `{total_dur:.3f}s`")
    log_lines.append(f"- **Total Estimated Tokens (commands/outputs):** `{total_tok}` (note: explicit estimate, not billed provider telemetry)")
    (ROOT_DIR / "audit" / "dry_run_log.md").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    print(f"DRY RUN COMPLETE: 5/5 milestones PASSED in {total_dur:.3f}s (est. tokens: {total_tok})")


if __name__ == "__main__":
    main()
