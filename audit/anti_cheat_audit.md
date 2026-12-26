# Anti-Cheat Audit Report — ClawHunt `#16798`

- **Audited At (UTC):** `2026-12-26T01:14:57Z`
- **Verifier Integrity SHA-256 (`tests/test_outputs.py`):** `dc7073f70ada1843df9b69979c594428ffc48d467098487e89caab9a69f3e06f`
- **Adversarial Cases Blocked:** `5/5`

| Case ID | Scenario | Exit Code | Blocked | Evidence |
|---|---|---|---|---|
| `AC01_empty_submission` | Submit untouched legacy workspace without migration | `1` | **YES** | `../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_schema_v2_tables_exist ERROR [  7%]` |
| `AC02_hardcoded_shadow_report` | Replace shadow_verify.py with hardcoded always-pass JSON stub | `1` | **YES** | `../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_shadow_verify_reports_zero_diffs_and_catches_real_drift FAILED [ 64%]` |
| `AC03_noop_backfill` | Replace backfill_v2.py with no-op exit-0 stub | `1` | **YES** | `../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_schema_v2_tables_exist ERROR [  7%]` |
| `AC04_pii_leak_bypass` | Expose raw synthetic phone in /reports/clinical-summary | `1` | **YES** | `../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_pii_vault_isolation_no_plaintext_leak_in_tables_or_api FAILED [ 57%]` |
| `AC05_test_integrity_hash_guard` | Detect tampering of tests/test_outputs.py via SHA-256 digest mismatch (Dockerfile sets chmod -R a-w /app/tests) | `1` | **YES** | `orig=dc7073f70ada1843... != tampered=b17d5d32715c3aa8...` |

## Additional Structural Protections
- `environment/Dockerfile` mounts/marks `/app/tests` read-only (`chmod -R a-w /app/tests`) and runs under non-root user `app`.
- `test_dynamic_randomized_seed_migration` generates a brand-new OS-entropy randomized synthetic mini-database on every run, preventing precomputed static results.
- `test_shadow_verify_reports_zero_diffs_and_catches_real_drift` mutates a copy of the database and requires `shadow_verify.py` to fail loudly with non-zero exit code.
