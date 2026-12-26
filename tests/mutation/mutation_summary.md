# Mutation Testing Report — ClawHunt `#16798` EMR Migration (20 Mutants)

- **Total Mutants:** 20
- **Killed:** 20
- **Survived:** 0
- **Kill Rate:** 100.0%
- **Total Duration:** 9.98s

| Mutant ID | Target File | Status | Caught By |
|---|---|---|---|
| `M01_overwrite_version_no` | `emr_service/app/migration_repo.py` | **KILLED** | `test_immutable_version_chain_and_idempotency - ...` |
| `M02_break_mpi_dedup` | `scripts/backfill_v2.py` | **KILLED** | `test_mpi_deduplication_and_crosswalk - Assertio...` |
| `M03_silent_drop_orphan_attachment` | `scripts/backfill_v2.py` | **KILLED** | `test_encounter_and_attachment_three_way_conservation` |
| `M04_silent_drop_invalid_encounter` | `scripts/backfill_v2.py` | **KILLED** | `test_encounter_and_attachment_three_way_conservation` |
| `M05_leak_plaintext_phone_summary` | `emr_service/app/migration_repo.py` | **KILLED** | `test_pii_vault_and_all_exports_zero_plaintext_leak` |
| `M06_skip_phone_masking_in_vault` | `scripts/backfill_v2.py` | **KILLED** | `test_pii_vault_and_all_exports_zero_plaintext_leak` |
| `M07_break_checkpoint_resume` | `scripts/backfill_v2.py` | **KILLED** | `test_resumable_checkpoint_actually_paused_and_resumed` |
| `M08_disable_create_idempotency` | `emr_service/app/migration_repo.py` | **KILLED** | `test_immutable_version_chain_and_idempotency - ...` |
| `M09_disable_update_idempotency` | `emr_service/app/migration_repo.py` | **KILLED** | `test_immutable_version_chain_and_idempotency - ...` |
| `M10_skip_icd10_shorthand_alias` | `emr_service/app/normalizers.py` | **KILLED** | `test_immutable_version_chain_and_idempotency - ...` |
| `M11_break_lossless_rollback_mirror` | `emr_service/app/migration_repo.py` | **KILLED** | `test_campus_routing_cutover_and_lossless_rollback` |
| `M12_break_allergy_semicolon_parsing` | `emr_service/app/normalizers.py` | **KILLED** | `test_allergies_and_orders_structured_extraction` |
| `M13_hardcode_shadow_verify_pass` | `scripts/shadow_verify.py` | **KILLED** | `test_shadow_verify_zero_diffs_and_catches_drift` |
| `M14_break_utc_conversion` | `emr_service/app/normalizers.py` | **KILLED** | `test_icd10_and_utc_normalization - AssertionErr...` |
| `M15_false_merge_near_match_mpi` | `scripts/backfill_v2.py` | **KILLED** | `test_mpi_deduplication_and_crosswalk - Assertio...` |
| `M16_bypass_cross_campus_allergy_block` | `emr_service/app/safety.py` | **KILLED** | `test_cross_campus_allergy_safety_blocks_409_and_audits_override` |
| `M17_billing_float_truncation_drift` | `emr_service/app/normalizers.py` | **KILLED** | `test_billing_claims_exact_integer_cent_conservation` |
| `M18_leak_home_address_in_export` | `emr_service/app/migration_repo.py` | **KILLED** | `test_pii_vault_and_all_exports_zero_plaintext_leak` |
| `M19_break_legacy_read_routing` | `emr_service/app/migration_repo.py` | **KILLED** | `test_v1_unmigrated_legacy_reads_and_campus_routing_switch` |
| `M20_skip_audit_reason_pii_redaction` | `emr_service/app/migration_repo.py` | **KILLED** | `test_allergy_override_reason_redacts_pii_in_audit_log` |
