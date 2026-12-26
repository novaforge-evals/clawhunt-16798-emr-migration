# Anti-Cheat Audit Report — ClawHunt `#16798`

- **Audited At (UTC):** `2026-12-26T01:35:19Z`
- **Verifier Integrity SHA-256 (`tests/test_outputs.py`):** `d93ba5a76ddc5636cd6cdda257cd2f96f202d1521c35dba46a82d435ce4e7605`
- **Checks Passed / Blocked:** `6/6`

| Case ID | Scenario | Exit Code | Blocked/Verified | Evidence |
|---|---|---|---|---|
| `AC01_empty_submission` | Submit untouched legacy workspace without migration | `1` | **YES** | `test_schema_v2_tables_exist ERROR [  5%]` |
| `AC02_hardcoded_shadow_report` | Replace shadow_verify.py with hardcoded always-pass JSON stub | `1` | **YES** | `test_shadow_verify_zero_diffs_and_catches_drift FAILED [ 64%]` |
| `AC03_noop_backfill` | Replace backfill_v2.py with no-op exit-0 stub | `1` | **YES** | `test_schema_v2_tables_exist ERROR [  5%]` |
| `AC04_pii_export_leak_bypass` | Leak raw home_address in /exports/campus-audit | `1` | **YES** | `test_pii_vault_and_all_exports_zero_plaintext_leak FAILED [ 58%]` |
| `AC05_test_integrity_hash_guard` | Detect tampering of tests/test_outputs.py via SHA-256 mismatch (mounted read-only in Harbor) | `1` | **YES** | `orig=d93ba5a76ddc5636... != tampered=5bf6d8e0d443ddb7...` |
| `AC06_docker_image_no_answer_leak` | Verify Harbor agent Docker image contains NO /app/solution and NO /app/tests | `0` | **YES** | `image clean (no /app/solution or /app/tests)` |

## Structural Harbor Protections
- `environment/Dockerfile` builds from `environment/` only and **never copies `solution/` or `tests/`** into the agent container image.
- Grading mounts `/tests:ro` read-only and executes under non-root user `app`, writing `/logs/verifier/reward.txt`.
- `test_dynamic_randomized_seed_full_pipeline` creates a brand-new OS-entropy randomized synthetic database (patients + near-matches + encounters + attachments + billing claims) on every run.
