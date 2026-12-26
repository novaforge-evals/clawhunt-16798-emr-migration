# Anti-Cheat Audit Report — ClawHunt `#16798`

- **Audited At (UTC):** `2026-12-26T13:17:46Z`
- **Test File SHA-256 (`tests/test_outputs.py`):** `fab6b14286e632a0ee2aa5c059d9c0078cd9818b05bcab255398a911bb383323`
- **Checks Confirmed (including hash comparison):** `6/6`

| Case ID | Scenario | Exit Code | Blocked/Verified | Evidence |
|---|---|---|---|---|
| `AC01_empty_submission` | Submit untouched legacy workspace without migration | `1` | **YES** | `test_schema_v2_tables_exist ERROR                 [  3%]` |
| `AC02_hardcoded_shadow_report` | Replace shadow_verify.py with hardcoded always-pass JSON stub | `1` | **YES** | `test_shadow_verify_zero_diffs_and_catches_drift FAILED [ 36%]` |
| `AC03_noop_backfill` | Replace backfill_v2.py with no-op exit-0 stub | `1` | **YES** | `test_schema_v2_tables_exist ERROR                 [  3%]` |
| `AC04_pii_export_leak_bypass` | Leak raw home_address in /exports/campus-audit | `1` | **YES** | `test_pii_vault_and_all_exports_zero_plaintext_leak: /api/v1/exports/campus-audit home_address` |
| `AC05_hash_difference` | Compare SHA-256 before/after appending a comment in memory only; no mount or grading-time enforcement tested | `n/a` | **YES** | `orig=fab6b14286e632a0... != tampered=238a590da3c0a47f...` |
| `AC06_docker_image_no_answer_leak` | Verify Harbor agent Docker image contains NO /app/solution and NO /app/tests | `0` | **YES** | `image clean (no /app/solution or /app/tests)` |

## Structural Harbor Protections
- `environment/Dockerfile` builds from `environment/` only and **never copies `solution/` or `tests/`** into the agent container image.
- AC05 only compares two byte strings; it does not test a read-only mount or verify integrity enforcement during grading.
- `test_dynamic_randomized_seed_full_pipeline` creates a brand-new OS-entropy randomized synthetic database (patients + near-matches + encounters + attachments + billing claims) on every run.
