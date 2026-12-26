"""Mutation testing harness: injects targeted semantic faults into isolated solution copies and verifies every one is killed."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
SOLUTION_PATCH = ROOT_DIR / "solution" / "patch_files"
TESTS_FILE = ROOT_DIR / "tests" / "test_outputs.py"

MUTANTS: list[dict] = [
    {
        "id": "M01_skip_version_no",
        "file": "emr_service/app/migration_repo.py",
        "target": 'new_ver = int(v2["current_version"]) + 1',
        "replacement": 'new_ver = int(v2["current_version"]) + 2',
        "desc": "Break immutable version chain by skipping a version",
    },
    {
        "id": "M02_break_mpi_dedup",
        "file": "scripts/backfill_v2.py",
        "target": 'id_hash = salted_hash(d["synthetic_identity_key"], salt)',
        "replacement": 'id_hash = salted_hash(d["legacy_patient_id"], salt)',
        "desc": "Skip cross-campus MPI deduplication",
    },
    {
        "id": "M03_silent_drop_orphan_attachment",
        "file": "scripts/backfill_v2.py",
        "target": '_quarantine(conn, "legacy_attachments", aid, "ORPHAN_ATTACHMENT", d)',
        "replacement": "pass",
        "desc": "Silently drop orphan attachments",
    },
    {
        "id": "M04_silent_drop_invalid_encounter",
        "file": "scripts/backfill_v2.py",
        "target": '_quarantine(conn, "legacy_encounters", eid, "INVALID_ICD10", d)',
        "replacement": "pass",
        "desc": "Silently drop invalid ICD-10 encounters",
    },
    {
        "id": "M05_leak_plaintext_phone_summary",
        "file": "emr_service/app/migration_repo.py",
        "target": "SELECT p.mpi_id, p.canonical_name, v.phone_masked, v.national_id_masked, v.address_masked,\n                   COUNT(e.encounter_id)",
        "replacement": "SELECT p.mpi_id, p.canonical_name, (SELECT lp.phone FROM legacy_patients lp JOIN mpi_crosswalk mc ON mc.legacy_patient_id=lp.legacy_patient_id WHERE mc.mpi_id=p.mpi_id LIMIT 1) AS phone_masked, v.national_id_masked, v.address_masked,\n                   COUNT(e.encounter_id)",
        "desc": "Leak raw plaintext phone in clinical summary",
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
        "target": 'if not resume:\n        return "", 0, 0, 0',
        "replacement": 'return "", 0, 0, 0\n    if False:\n        return "", 0, 0, 0',
        "desc": "Disable checkpoint resumption so --resume starts over",
    },
    {
        "id": "M08_disable_create_idempotency",
        "file": "emr_service/app/migration_repo.py",
        "target": 'if idem:\n            ex = conn.execute("SELECT encounter_id FROM encounters_v2 WHERE idempotency_key = ?", (idem,)).fetchone()',
        "replacement": 'idem = None\n        if idem:\n            ex = conn.execute("SELECT encounter_id FROM encounters_v2 WHERE idempotency_key = ?", (idem,)).fetchone()',
        "desc": "Disable encounter creation idempotency_key guard",
    },
    {
        "id": "M09_disable_update_idempotency",
        "file": "emr_service/app/migration_repo.py",
        "target": 'ex_ver = conn.execute(\n                "SELECT encounter_id FROM encounter_versions WHERE idempotency_key = ?",',
        "replacement": 'idem = None\n            ex_ver = conn.execute(\n                "SELECT encounter_id FROM encounter_versions WHERE idempotency_key = ?",',
        "desc": "Disable encounter update idempotency_key guard",
    },
    {
        "id": "M10_skip_icd10_shorthand_alias",
        "file": "emr_service/app/normalizers.py",
        "target": "if cleaned in ICD10_ALIASES:\n        return ICD10_ALIASES[cleaned]",
        "replacement": "if False and cleaned in ICD10_ALIASES:\n        return ICD10_ALIASES[cleaned]",
        "desc": "Skip shorthand ICD-10 normalization (DM2/HTN)",
    },
    {
        "id": "M11_break_lossless_rollback_mirror",
        "file": "emr_service/app/migration_repo.py",
        "target": "# Mirror to legacy tables for lossless rollback\n            conn.execute(",
        "replacement": "# Broken rollback\n            if False: conn.execute(",
        "desc": "Skip mirroring v2 encounter writes back to legacy_encounters",
    },
    {
        "id": "M12_break_allergy_semicolon_parsing",
        "file": "emr_service/app/normalizers.py",
        "target": 'for chunk in s.split(";"):',
        "replacement": "for chunk in [s]:",
        "desc": "Fail to split semicolon-delimited allergies",
    },
    {
        "id": "M13_hardcode_shadow_verify_pass",
        "file": "scripts/shadow_verify.py",
        "target": 'diffs.append((entity, key, field, old, new))',
        "replacement": 'if field == "icd10_code": continue\n                diffs.append((entity, key, field, old, new))',
        "desc": "Blind shadow_verify to ICD-10 drift",
    },
    {
        "id": "M14_break_utc_conversion",
        "file": "emr_service/app/normalizers.py",
        "target": 'return dt.strftime("%Y-%m-%dT%H:%M:%SZ")',
        "replacement": 'return dt.strftime("%Y-%m-%d %H:%M:%S")',
        "desc": "Emit non-ISO-8601-Z timestamps",
    },
    {
        "id": "M15_false_merge_near_match_mpi",
        "file": "scripts/backfill_v2.py",
        "target": 'id_hash = salted_hash(d["synthetic_identity_key"], salt)',
        "replacement": 'id_hash = salted_hash(f"{d[\'full_name\']}:{d[\'birth_date\']}", salt)',
        "desc": "Falsely merge distinct patients sharing name + birth_date (MPI over-merging)",
    },
    {
        "id": "M16_bypass_cross_campus_allergy_block",
        "file": "emr_service/app/safety.py",
        "target": "if med_l == al_l or med_l in matched_class or any(tok in med_l for tok in matched_class):",
        "replacement": "if False:",
        "desc": "Bypass cross-campus allergy-medication contraindication 409 block",
    },
    {
        "id": "M17_billing_float_truncation_drift",
        "file": "emr_service/app/normalizers.py",
        "target": 'cents = int(dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)',
        "replacement": "cents = int(float(dec) * 100)",
        "desc": "Replace Decimal exact cents with lossy binary float truncation",
    },
    {
        "id": "M18_leak_home_address_in_export",
        "expected_test": "test_pii_vault_and_all_exports_zero_plaintext_leak",
        "file": "emr_service/app/migration_repo.py",
        "target": "SELECT p.mpi_id, p.canonical_name, v.phone_masked, v.national_id_masked, v.address_masked,\n               e.encounter_id, ev.icd10_code",
        "replacement": "SELECT p.mpi_id, p.canonical_name, v.phone_masked, v.national_id_masked, (SELECT lp.home_address FROM legacy_patients lp JOIN mpi_crosswalk mc ON mc.legacy_patient_id=lp.legacy_patient_id WHERE mc.mpi_id=p.mpi_id LIMIT 1) AS address_masked,\n               e.encounter_id, ev.icd10_code",
        "desc": "Leak raw plaintext home_address in /exports/campus-audit",
    },
    {
        "id": "M19_break_legacy_read_routing",
        "expected_test": "test_shadow_real_sources_and_campus_isolation",
        "file": "emr_service/app/migration_repo.py",
        "target": "return _format_legacy_encounter(conn, leg, mpi_id, source)",
        "replacement": 'return _format_legacy_encounter(conn, {**leg, "status": v2["status"]} if v2 else leg, mpi_id, source)',
        "desc": "Serve v2 status in a 200 shadow encounter response still labelled shadow",
    },
    {
        "id": "M20_skip_audit_reason_pii_redaction",
        "expected_test": "test_allergy_override_reason_redacts_pii_in_audit_log",
        "file": "emr_service/app/migration_repo.py",
        "target": 'details = scrub({"override_reason": reason, "conflicts": conflicts})',
        "replacement": 'details = {"override_reason": reason, "conflicts": scrub(conflicts)}',
        "desc": "Leak the override reason while redacting conflicts",
    },
    {
        "id": "M21_raw_conflicts",
        "expected_test": "test_allergy_override_reason_redacts_pii_in_audit_log",
        "file": "emr_service/app/migration_repo.py",
        "target": 'details = scrub({"override_reason": reason, "conflicts": conflicts})',
        "replacement": 'details = {"override_reason": scrub(reason), "conflicts": conflicts}',
        "desc": "Redact the reason but store raw medication and conflict text",
    },
    {
        "id": "M22_erase_clinical_reason",
        "expected_test": "test_cross_campus_allergy_safety_blocks_409_and_audits_override",
        "file": "emr_service/app/migration_repo.py",
        "target": 'details = scrub({"override_reason": reason, "conflicts": conflicts})',
        "replacement": 'details = scrub({"override_reason": "[MASKED]", "conflicts": conflicts})',
        "desc": "Remove the entire clinical justification rather than only PII",
    },
    {
        "id": "M23_ignore_unmapped_pii",
        "expected_test": "test_allergy_override_reason_redacts_pii_in_audit_log",
        "file": "emr_service/app/migration_repo.py",
        "target": 'for p in profiles for k in ("phone", "national_id", "home_address")',
        "replacement": 'for p in profiles if p["legacy_patient_id"] == legacy_patient_id for k in ("phone", "national_id", "home_address")',
        "desc": "Omit same-identity remote PII from known values",
    },
    {
        "id": "M24_skip_legacy_allergy_history",
        "expected_test": "test_cross_campus_profile_and_history_before_backfill",
        "file": "emr_service/app/migration_repo.py",
        "target": 'combined.extend(parse_allergies(row["allergies_json"])[0])',
        "replacement": "pass",
        "desc": "Ignore unmigrated historical encounter allergies",
    },
]


def assertion_failure(report: Path, exit_code: int) -> str | None:
    """Accept a single pytest call-phase assertion, never setup/collection/runtime errors."""
    if exit_code != 1 or not report.exists():
        return None
    try:
        root = ET.parse(report)
    except ET.ParseError:
        return None
    failures = root.findall(".//testcase[failure]")
    if len(failures) != 1 or root.find(".//error") is not None:
        return None
    case = failures[0]
    failure = case.find("failure")
    trace = failure.text or ""
    if not case.get("classname", "").endswith("test_outputs"):
        return None
    # Plain asserts keep the exception type in JUnit even without a message.
    if not failure.get("message", "").startswith("AssertionError"):
        return None
    if "test_outputs.py:" not in trace or "    assert " not in trace:
        return None
    return case.get("name")


def run_mutants(out_json: Path, out_md: Path | None = None) -> dict:
    t0 = time.time()
    results = []
    killed = 0
    for m in MUTANTS:
        with tempfile.TemporaryDirectory(prefix=f"mut_{m['id']}_") as td:
            ws = Path(td) / "workspace"
            shutil.copytree(ROOT_DIR / "workspace", ws)
            shutil.copytree(SOLUTION_PATCH / "emr_service", ws / "emr_service", dirs_exist_ok=True)
            shutil.copytree(SOLUTION_PATCH / "scripts", ws / "scripts", dirs_exist_ok=True)

            fpath = ws / m["file"]
            src = fpath.read_text(encoding="utf-8")
            if src.count(m["target"]) != 1:
                raise ValueError(f"Expected exactly one target for {m['id']} in {m['file']}")
            if m["id"].startswith("M18"):
                audit = src.split("def export_campus_audit_deidentified(")[1].split("\ndef ")[0]
                if m["target"] not in audit:
                    raise ValueError("M18 must mutate only the campus audit export")
            mutated = src.replace(m["target"], m["replacement"])
            compile(mutated, m["file"], "exec")
            fpath.write_text(mutated, encoding="utf-8")
            report = Path(td) / "pytest.xml"
            env = dict(os.environ)
            env["EMR_TARGET_WORKSPACE"] = str(ws)
            mt0 = time.time()
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", str(TESTS_FILE), "-q", "--tb=short", "--assert=plain", "-x", "-p", "no:cacheprovider", f"--junitxml={report}"],
                env=env, capture_output=True, text=True, timeout=90,
            )
            dur = round(time.time() - mt0, 2)
            caught_clean = assertion_failure(report, proc.returncode)
            if m.get("expected_test") and caught_clean != m["expected_test"]:
                caught_clean = None
            is_killed = bool(caught_clean)
            if is_killed:
                killed += 1
            else:
                caught_clean = "SURVIVED" if proc.returncode == 0 else "INVALID: no behavioral assertion"
            results.append({
                "id": m["id"],
                "file": m["file"],
                "description": m["desc"],
                "killed": is_killed,
                "exit_code": proc.returncode,
                "duration_sec": dur,
                "caught_by": caught_clean,
            })
            print(f"  [{'KILLED' if is_killed else 'SURVIVED'}] {m['id']:<40s} ({dur:.2f}s) | {caught_clean[:60]}")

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
            f"# Mutation Testing Report — ClawHunt `#16798` EMR Migration ({total} Mutants)",
            "",
            f"- **Total Mutants:** {total}",
            f"- **Killed:** {killed}",
            f"- **Survived:** {total - killed}",
            f"- **Kill Rate:** {kill_rate * 100:.1f}%",
            f"- **Total Duration:** {summary['total_duration_sec']:.2f}s",
            "",
            "Only a pytest call-phase AssertionError in test_outputs.py counts; startup, collection and runtime errors do not.",
            "",
            "| Mutant ID | Target File | Fault | Status | Caught By |",
            "|---|---|---|---|---|",
        ]
        for r in results:
            lines.append(f"| `{r['id']}` | `{r['file']}` | {r['description']} | **{'KILLED' if r['killed'] else 'SURVIVED'}** | `{r['caught_by']}` |")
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
