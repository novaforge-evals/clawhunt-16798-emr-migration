"""Mutation testing harness: injects 14 real semantic faults into isolated solution copies and verifies tests catch them."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SOLUTION_PATCH = ROOT_DIR / "solution" / "patch_files"
TESTS_FILE = ROOT_DIR / "tests" / "test_outputs.py"

MUTANTS: list[dict] = [
    {
        "id": "M01_overwrite_version_no",
        "file": "emr_service/app/migration_repo.py",
        "target": "new_ver = int(v2[\"current_version\"]) + 1",
        "replacement": "new_ver = int(v2[\"current_version\"])",
        "desc": "Break immutable version chain by reusing current_version (collision/overwrite)",
    },
    {
        "id": "M02_break_mpi_dedup",
        "file": "scripts/backfill_v2.py",
        "target": 'id_hash = salted_hash(d["synthetic_identity_key"], salt)',
        "replacement": 'id_hash = salted_hash(d["legacy_patient_id"], salt)',
        "desc": "Skip cross-campus MPI deduplication by hashing legacy_patient_id instead of synthetic_identity_key",
    },
    {
        "id": "M03_silent_drop_orphan_attachment",
        "file": "scripts/backfill_v2.py",
        "target": '_quarantine(conn, "legacy_attachments", aid, "ORPHAN_ATTACHMENT", d)',
        "replacement": "pass",
        "desc": "Silently drop orphan attachments instead of quarantining them",
    },
    {
        "id": "M04_silent_drop_invalid_encounter",
        "file": "scripts/backfill_v2.py",
        "target": '_quarantine(conn, "legacy_encounters", eid, "INVALID_ICD10", d)',
        "replacement": "pass",
        "desc": "Silently drop invalid ICD-10 encounters instead of quarantining them",
    },
    {
        "id": "M05_leak_plaintext_phone_summary",
        "file": "emr_service/app/migration_repo.py",
        "target": "SELECT p.mpi_id, p.canonical_name, v.phone_masked, v.national_id_masked,",
        "replacement": "SELECT p.mpi_id, p.canonical_name, (SELECT lp.phone FROM legacy_patients lp JOIN mpi_crosswalk mc ON mc.legacy_patient_id=lp.legacy_patient_id WHERE mc.mpi_id=p.mpi_id LIMIT 1) AS phone_masked, v.national_id_masked,",
        "desc": "Leak raw plaintext phone inside de-identified clinical summary endpoint",
    },
    {
        "id": "M06_skip_phone_masking_in_vault",
        "file": "scripts/backfill_v2.py",
        "target": 'mask_phone(d["phone"]),',
        "replacement": 'd["phone"],',
        "desc": "Store raw plaintext phone inside patient_pii_vault.phone_masked",
    },
    {
        "id": "M07_break_checkpoint_resume",
        "file": "scripts/backfill_v2.py",
        "target": "if not resume:\n        return \"\", 0, 0, 0",
        "replacement": "return \"\", 0, 0, 0\n    if False:\n        return \"\", 0, 0, 0",
        "desc": "Disable checkpoint resumption so --resume starts over from empty cursor",
    },
    {
        "id": "M08_disable_create_idempotency",
        "file": "emr_service/app/migration_repo.py",
        "target": 'if idem:\n            ex = conn.execute("SELECT encounter_id FROM encounters_v2 WHERE idempotency_key = ?", (idem,)).fetchone()',
        "replacement": 'if False and idem:\n            ex = conn.execute("SELECT encounter_id FROM encounters_v2 WHERE idempotency_key = ?", (idem,)).fetchone()',
        "desc": "Disable encounter creation idempotency_key guard",
    },
    {
        "id": "M09_disable_update_idempotency",
        "file": "emr_service/app/migration_repo.py",
        "target": 'ex_ver = conn.execute(\n                "SELECT encounter_id FROM encounter_versions WHERE idempotency_key = ?",',
        "replacement": 'ex_ver = None if True else conn.execute(\n                "SELECT encounter_id FROM encounter_versions WHERE idempotency_key = ?",',
        "desc": "Disable encounter update idempotency_key guard",
    },
    {
        "id": "M10_skip_icd10_shorthand_alias",
        "file": "emr_service/app/normalizers.py",
        "target": 'if cleaned in ICD10_ALIASES:\n        return ICD10_ALIASES[cleaned]',
        "replacement": 'if False and cleaned in ICD10_ALIASES:\n        return ICD10_ALIASES[cleaned]',
        "desc": "Skip shorthand ICD-10 normalization (DM2/HTN)",
    },
    {
        "id": "M11_break_lossless_rollback_mirror",
        "file": "emr_service/app/migration_repo.py",
        "target": "# Always mirror to legacy tables so rollback to legacy stays lossless\n            conn.execute(",
        "replacement": "# Broken rollback: skip mirroring to legacy table\n            if False: conn.execute(",
        "desc": "Skip mirroring v2 encounter writes back to legacy_encounters (breaks lossless rollback)",
    },
    {
        "id": "M12_break_allergy_semicolon_parsing",
        "file": "emr_service/app/normalizers.py",
        "target": 'for chunk in s.split(";"):',
        "replacement": 'for chunk in [s]:',
        "desc": "Do not split semicolon-delimited allergies",
    },
    {
        "id": "M13_hardcode_shadow_verify_pass",
        "file": "scripts/shadow_verify.py",
        "target": 'if expected_icd and latest and latest["icd10_code"] != expected_icd:',
        "replacement": 'if False and expected_icd and latest and latest["icd10_code"] != expected_icd:',
        "desc": "Blind shadow_verify to ICD-10 drift",
    },
    {
        "id": "M14_break_utc_conversion",
        "file": "emr_service/app/normalizers.py",
        "target": 'return dt.strftime("%Y-%m-%dT%H:%M:%SZ")',
        "replacement": 'return dt.strftime("%Y-%m-%d %H:%M:%S")',
        "desc": "Emit non-ISO-8601-Z timestamps",
    },
]


def run_mutants(out_json: Path, out_md: Path | None = None) -> dict:
    t0 = time.time()
    results = []
    killed = 0
    for m in MUTANTS:
        with tempfile.TemporaryDirectory(prefix=f"mut_{m['id']}_") as td:
            ws = Path(td) / "workspace"
            shutil.copytree(ROOT_DIR / "workspace", ws)
            # Apply clean solution patch first
            shutil.copytree(SOLUTION_PATCH / "emr_service", ws / "emr_service", dirs_exist_ok=True)
            shutil.copytree(SOLUTION_PATCH / "scripts", ws / "scripts", dirs_exist_ok=True)

            fpath = ws / m["file"]
            src = fpath.read_text(encoding="utf-8")
            assert m["target"] in src, f"Mutant {m['id']} target snippet not found in {m['file']}"
            mutated = src.replace(m["target"], m["replacement"], 1)
            fpath.write_text(mutated, encoding="utf-8")

            env = dict(os.environ)
            env["EMR_TARGET_WORKSPACE"] = str(ws)
            mt0 = time.time()
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", str(TESTS_FILE), "-q", "--tb=no", "-x"],
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
            )
            dur = round(time.time() - mt0, 2)
            is_killed = proc.returncode != 0
            if is_killed:
                killed += 1
            first_fail = next(
                (ln.strip() for ln in (proc.stdout + proc.stderr).splitlines() if ln.startswith("FAILED")),
                "exit!=0" if is_killed else "SURVIVED",
            )
            results.append({
                "id": m["id"],
                "file": m["file"],
                "description": m["desc"],
                "killed": is_killed,
                "exit_code": proc.returncode,
                "duration_sec": dur,
                "caught_by": first_fail,
            })
            print(f"  [{'KILLED' if is_killed else 'SURVIVED'}] {m['id']:<38s} ({dur:.2f}s) | {first_fail[:80]}")

    total = len(MUTANTS)
    kill_rate = round(killed / total, 4) if total else 0.0
    summary = {
        "total_mutants": total,
        "killed": killed,
        "survived": total - killed,
        "kill_rate": kill_rate,
        "total_duration_sec": round(time.time() - t0, 2),
        "results": results,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if out_md:
        lines = [
            "# Mutation Testing Report — ClawHunt #16798 EMR Migration",
            "",
            f"- **Total Mutants:** {total}",
            f"- **Killed:** {killed}",
            f"- **Survived:** {total - killed}",
            f"- **Kill Rate:** {kill_rate * 100:.1f}%",
            f"- **Total Duration:** {summary['total_duration_sec']:.2f}s",
            "",
            "| Mutant ID | Target File | Status | Caught By |",
            "|---|---|---|---|",
        ]
        for r in results:
            lines.append(f"| `{r['id']}` | `{r['file']}` | **{'KILLED' if r['killed'] else 'SURVIVED'}** | `{r['caught_by']}` |")
        out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", default=str(ROOT_DIR / "tests" / "mutation" / "mutation_report.json"))
    p.add_argument("--md", default=str(ROOT_DIR / "tests" / "mutation" / "mutation_summary.md"))
    a = p.parse_args()
    summary = run_mutants(Path(a.out), Path(a.md))
    print(f"\nMUTATION SUMMARY: {summary['killed']}/{summary['total_mutants']} killed ({summary['kill_rate']*100:.1f}%)")
    if summary["survived"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
