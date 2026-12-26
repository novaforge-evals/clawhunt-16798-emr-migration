# Mutation Testing Report — ClawHunt `#16798` EMR Migration (24 Mutants)

- **Total Mutants:** 24
- **Killed:** 24
- **Survived:** 0
- **Kill Rate:** 100.0%
- **Total Duration:** 17.07s

Only a pytest call-phase AssertionError in test_outputs.py counts; startup, collection and runtime errors do not.

| Mutant ID | Target File | Fault | Status | Caught By |
|---|---|---|---|---|
| `M01_skip_version_no` | `emr_service/app/migration_repo.py` | Break immutable version chain by skipping a version | **KILLED** | `test_immutable_version_chain_and_idempotency` |
| `M02_break_mpi_dedup` | `scripts/backfill_v2.py` | Skip cross-campus MPI deduplication | **KILLED** | `test_mpi_deduplication_and_crosswalk` |
| `M03_silent_drop_orphan_attachment` | `scripts/backfill_v2.py` | Silently drop orphan attachments | **KILLED** | `test_encounter_and_attachment_three_way_conservation` |
| `M04_silent_drop_invalid_encounter` | `scripts/backfill_v2.py` | Silently drop invalid ICD-10 encounters | **KILLED** | `test_encounter_and_attachment_three_way_conservation` |
| `M05_leak_plaintext_phone_summary` | `emr_service/app/migration_repo.py` | Leak raw plaintext phone in clinical summary | **KILLED** | `test_pii_vault_and_all_exports_zero_plaintext_leak` |
| `M06_skip_phone_masking_in_vault` | `scripts/backfill_v2.py` | Store raw plaintext phone inside patient_pii_vault.phone_masked | **KILLED** | `test_pii_vault_and_all_exports_zero_plaintext_leak` |
| `M07_break_checkpoint_resume` | `scripts/backfill_v2.py` | Disable checkpoint resumption so --resume starts over | **KILLED** | `test_resumable_checkpoint_actually_paused_and_resumed` |
| `M08_disable_create_idempotency` | `emr_service/app/migration_repo.py` | Disable encounter creation idempotency_key guard | **KILLED** | `test_immutable_version_chain_and_idempotency` |
| `M09_disable_update_idempotency` | `emr_service/app/migration_repo.py` | Disable encounter update idempotency_key guard | **KILLED** | `test_immutable_version_chain_and_idempotency` |
| `M10_skip_icd10_shorthand_alias` | `emr_service/app/normalizers.py` | Skip shorthand ICD-10 normalization (DM2/HTN) | **KILLED** | `test_immutable_version_chain_and_idempotency` |
| `M11_break_lossless_rollback_mirror` | `emr_service/app/migration_repo.py` | Skip mirroring v2 encounter writes back to legacy_encounters | **KILLED** | `test_campus_routing_cutover_and_lossless_rollback` |
| `M12_break_allergy_semicolon_parsing` | `emr_service/app/normalizers.py` | Fail to split semicolon-delimited allergies | **KILLED** | `test_allergies_and_orders_structured_extraction` |
| `M13_hardcode_shadow_verify_pass` | `scripts/shadow_verify.py` | Blind shadow_verify to ICD-10 drift | **KILLED** | `test_shadow_verify_zero_diffs_and_catches_drift` |
| `M14_break_utc_conversion` | `emr_service/app/normalizers.py` | Emit non-ISO-8601-Z timestamps | **KILLED** | `test_icd10_and_utc_normalization` |
| `M15_false_merge_near_match_mpi` | `scripts/backfill_v2.py` | Falsely merge distinct patients sharing name + birth_date (MPI over-merging) | **KILLED** | `test_mpi_deduplication_and_crosswalk` |
| `M16_bypass_cross_campus_allergy_block` | `emr_service/app/safety.py` | Bypass cross-campus allergy-medication contraindication 409 block | **KILLED** | `test_cross_campus_allergy_safety_blocks_409_and_audits_override` |
| `M17_billing_float_truncation_drift` | `emr_service/app/normalizers.py` | Replace Decimal exact cents with lossy binary float truncation | **KILLED** | `test_billing_claims_exact_integer_cent_conservation` |
| `M18_leak_home_address_in_export` | `emr_service/app/migration_repo.py` | Leak raw plaintext home_address in /exports/campus-audit | **KILLED** | `test_pii_vault_and_all_exports_zero_plaintext_leak` |
| `M19_break_legacy_read_routing` | `emr_service/app/migration_repo.py` | Serve v2 status in a 200 shadow encounter response still labelled shadow | **KILLED** | `test_shadow_real_sources_and_campus_isolation` |
| `M20_skip_audit_reason_pii_redaction` | `emr_service/app/migration_repo.py` | Leak the override reason while redacting conflicts | **KILLED** | `test_allergy_override_reason_redacts_pii_in_audit_log` |
| `M21_raw_conflicts` | `emr_service/app/migration_repo.py` | Redact the reason but store raw medication and conflict text | **KILLED** | `test_allergy_override_reason_redacts_pii_in_audit_log` |
| `M22_erase_clinical_reason` | `emr_service/app/migration_repo.py` | Remove the entire clinical justification rather than only PII | **KILLED** | `test_cross_campus_allergy_safety_blocks_409_and_audits_override` |
| `M23_ignore_unmapped_pii` | `emr_service/app/migration_repo.py` | Omit same-identity remote PII from known values | **KILLED** | `test_allergy_override_reason_redacts_pii_in_audit_log` |
| `M24_skip_legacy_allergy_history` | `emr_service/app/migration_repo.py` | Ignore unmigrated historical encounter allergies | **KILLED** | `test_cross_campus_profile_and_history_before_backfill` |
