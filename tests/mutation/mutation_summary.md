# Mutation Testing Report — ClawHunt #16798 EMR Migration

- **Total Mutants:** 14
- **Killed:** 14
- **Survived:** 0
- **Kill Rate:** 100.0%
- **Total Duration:** 9.01s

| Mutant ID | Target File | Status | Caught By |
|---|---|---|---|
| `M01_overwrite_version_no` | `emr_service/app/migration_repo.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_immutable_version_chain_and_idempotency` |
| `M02_break_mpi_dedup` | `scripts/backfill_v2.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_mpi_deduplication_and_crosswalk` |
| `M03_silent_drop_orphan_attachment` | `scripts/backfill_v2.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_encounter_and_attachment_conservation_with_quarantine` |
| `M04_silent_drop_invalid_encounter` | `scripts/backfill_v2.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_encounter_and_attachment_conservation_with_quarantine` |
| `M05_leak_plaintext_phone_summary` | `emr_service/app/migration_repo.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_pii_vault_isolation_no_plaintext_leak_in_tables_or_api` |
| `M06_skip_phone_masking_in_vault` | `scripts/backfill_v2.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_pii_vault_isolation_no_plaintext_leak_in_tables_or_api` |
| `M07_break_checkpoint_resume` | `scripts/backfill_v2.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_resumable_checkpoint_actually_paused_and_resumed` |
| `M08_disable_create_idempotency` | `emr_service/app/migration_repo.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_immutable_version_chain_and_idempotency` |
| `M09_disable_update_idempotency` | `emr_service/app/migration_repo.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_immutable_version_chain_and_idempotency` |
| `M10_skip_icd10_shorthand_alias` | `emr_service/app/normalizers.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_immutable_version_chain_and_idempotency` |
| `M11_break_lossless_rollback_mirror` | `emr_service/app/migration_repo.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_campus_routing_cutover_and_lossless_rollback` |
| `M12_break_allergy_semicolon_parsing` | `emr_service/app/normalizers.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_allergies_and_orders_structured_extraction` |
| `M13_hardcode_shadow_verify_pass` | `scripts/shadow_verify.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_shadow_verify_reports_zero_diffs_and_catches_real_drift` |
| `M14_break_utc_conversion` | `emr_service/app/normalizers.py` | **KILLED** | `FAILED ../../../scratch/clawhunt-p16798/tests/test_outputs.py::test_icd10_and_utc_normalization` |
