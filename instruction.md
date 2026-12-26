# Task: Zero-Downtime Migration of Legacy Flat EMR Storage to a Versioned, De-identified Model

## Background
You have been assigned to modernize an active multi-campus synthetic Electronic Medical Record (EMR) backend located in `workspace/` (FastAPI + SQLite WAL). The legacy service currently stores all patient demographics, encounter notes, allergies, orders, and attachments inside flat tables (`legacy_patients`, `legacy_encounters`, `legacy_attachments`).

The service serves three hospital campuses (`NORTH`, `SOUTH`, `EAST`) continuously and **cannot be shut down for a destructive schema swap**. All data in this repository is 100% synthetic and contains zero real patient information.

## Current Deficiencies in `workspace/`
1. **In-place mutation destroys clinical history**: `PUT /api/v1/encounters/{encounter_id}` overwrites diagnosis, notes, allergies, and orders in place with no immutable version chain.
2. **Duplicate patient identities across campuses (no MPI)**: The same patient registered at multiple campuses appears under separate `legacy_patient_id` values sharing the same `synthetic_identity_key`.
3. **Plaintext synthetic PII leakage**: Clinical records and summary reports (`/api/v1/reports/clinical-summary`) expose raw `phone` and `national_id` values directly.
4. **Dirty/non-canonical clinical encodings**: Legacy encounters mix shorthand/non-standard ICD-10 codes (`j069`, `DM2`, `HTN`, `i10 `, `e119`), mixed timezone timestamps (`2026-05-01 09:30:00+08:00`, `2026-05-01T01:30:00Z`, naive strings), free-form allergy text/JSON, invalid/corrupt records, and orphan attachments referencing missing encounters.
5. **No Expand–DualWrite–Backfill–ShadowRead–Cutover–Rollback capability**: There is no v2 schema, no idempotent dual-write, no resumable cursor backfill, no shadow-read diff audit, and no per-campus routing flag with lossless rollback.

## Required Engineering Outcomes
You must evolve `workspace/` **in place** while keeping all existing `/api/v1/*` endpoints backwards compatible:

### 1. Expand Schema (v2 Normalized + Privacy Vault + Migration State)
Create idempotent schema initialization ensuring these tables exist alongside the untouched legacy tables:
- `mpi_patients` (`mpi_id` PK, `identity_hash` UNIQUE, `canonical_name`, `birth_date`, `sex`, `created_at_utc`)
- `mpi_crosswalk` (`legacy_patient_id` PK, `mpi_id` FK, `campus_code`, `source_status`, `mapped_at_utc`)
- `patient_pii_vault` (`mpi_id` PK/FK, `phone_masked`, `national_id_masked`, `phone_hash`, `national_id_hash`, `phone_raw_enc`, `national_id_raw_enc`, `updated_at_utc`)
- `encounters_v2` (`encounter_id` PK, `mpi_id` FK, `campus_code`, `current_version`, `status`, `admitted_at_utc`, `updated_at_utc`, `idempotency_key` UNIQUE nullable)
- `encounter_versions` (`version_id` PK, `encounter_id` FK, `version_no` INT, `icd10_code`, `diagnosis_text`, `clinical_notes`, `recorded_at_utc`, `editor_id`, `change_reason`, `idempotency_key` UNIQUE nullable, UNIQUE(`encounter_id`, `version_no`))
- `patient_allergies` (`allergy_id` PK, `mpi_id` FK, `encounter_id`, `substance`, `severity`, `reaction`, `recorded_at_utc`, UNIQUE(`mpi_id`, `substance`, `encounter_id`))
- `clinical_orders` (`order_id` PK, `encounter_id` FK, `mpi_id` FK, `order_type`, `item_name`, `dose`, `status`, `ordered_at_utc`, UNIQUE(`encounter_id`, `order_type`, `item_name`, `dose`))
- `encounter_attachments_v2` (`attachment_id` PK, `encounter_id` FK, `mpi_id` FK, `file_name`, `mime_type`, `sha256_digest`, `migrated_at_utc`)
- `migration_checkpoints` (`job_name` PK, `last_cursor`, `batches_completed`, `rows_processed`, `rows_quarantined`, `updated_at_utc`)
- `migration_quarantine` (`quarantine_id` PK, `source_table`, `source_id`, `reason_code`, `raw_payload`, `quarantined_at_utc`, UNIQUE(`source_table`, `source_id`))
- `shadow_read_diffs` (`diff_id` PK, `entity_type`, `entity_id`, `field_name`, `legacy_value`, `v2_value`, `detected_at_utc`)
- `campus_routing_flags` (`campus_code` PK, `read_mode` in `('legacy','shadow','v2')`, `dual_write_enabled` INT, `updated_at_utc`)

### 2. Dual-Write, Immutable Versioning & Idempotency
- Creating or updating an encounter (`POST /api/v1/encounters`, `PUT /api/v1/encounters/{id}`, `POST /api/v2/encounters`, `PUT /api/v2/encounters/{id}`) must atomically update both legacy and v2 tables when dual-write is active (including when a campus is routed to `v2`, writes must remain mirrored back into legacy tables so rollback is lossless).
- Encounter updates must **never overwrite prior rows in `encounter_versions`**; each distinct update appends `version_no = previous + 1`.
- Repeated write requests carrying the same `idempotency_key` must be idempotent and return the existing record without duplicating versions or encounters.

### 3. Resumable Cursor Backfill CLI (`scripts/backfill_v2.py`)
Provide `python3 scripts/backfill_v2.py --db <path> --batch-size <n> [--max-batches <m>] [--resume]` that:
- Migrates `legacy_patients`, `legacy_encounters`, and `legacy_attachments` in deterministic primary-key cursor order.
- Deduplicates cross-campus patients via `synthetic_identity_key` into a single `mpi_id` and records every `legacy_patient_id` in `mpi_crosswalk`.
- Normalizes ICD-10 codes to canonical uppercase dotted format (e.g., `j069` -> `J06.9`, `DM2` -> `E11.9`, `HTN` -> `I10`, `i10 ` -> `I10`, `e119` -> `E11.9`, `k219` -> `K21.9`, `n390` -> `N39.0`, `m545` -> `M54.5`, `j459` -> `J45.9`, `r074` -> `R07.4`, etc.).
- Converts all timestamps to strict ISO-8601 UTC (`YYYY-MM-DDTHH:MM:SSZ`).
- Parses structured/semi-structured allergies JSON or semicolon text into `patient_allergies`, and orders JSON into `clinical_orders`.
- Isolates unmappable/invalid encounters and orphan attachments into `migration_quarantine` (zero silent drops; `migrated + quarantined == total_source_rows`).
- Persists progress after every batch in `migration_checkpoints` so stopping with `--max-batches` and resuming with `--resume` completes cleanly, and re-running the backfill produces **zero duplicate rows**.

### 4. Shadow-Read Verifier & Per-Campus Cutover / Lossless Rollback
- Provide `python3 scripts/shadow_verify.py --db <path> --out <json_path>` checking MPI linkage, encounter counts, canonicalized diagnosis/UTC parity, attachment conservation, and PII non-leakage, recording any mismatches into `shadow_read_diffs`.
- Provide per-campus routing control endpoints:
  - `GET /api/v2/admin/routing`
  - `POST /api/v2/admin/routing/{campus_code}` with JSON `{"read_mode": "legacy"|"shadow"|"v2", "dual_write_enabled": true|false}`
- Switching a campus `legacy -> shadow -> v2 -> legacy` must preserve all writes created while in `v2` mode with zero data loss.

### 5. Backwards-Compatible v1 Endpoints, New v2 Endpoints & Zero Plaintext PII Leakage
- All existing `/api/v1/*` routes remain functional; `GET /api/v1/patients/{legacy_patient_id}` resolves via `mpi_crosswalk` when present.
- Provide `/api/v2/patients/{id_or_mpi}` (accepting either `mpi_id` or `legacy_patient_id`), `/api/v2/encounters/{encounter_id}`, `/api/v2/encounters/{encounter_id}/versions`, and `/api/v2/reports/clinical-summary`.
- **De-identification requirement**: Clinical tables (`encounters_v2`, `encounter_versions`, `patient_allergies`, `clinical_orders`, `mpi_patients`) and summary/report endpoints (`/api/v1/reports/clinical-summary`, `/api/v2/reports/clinical-summary`, `/api/v2/patients/*`) must **never expose raw plaintext phone numbers or national IDs**. Store masked + salted SHA-256 hash tokens and base64/obfuscated vault blobs inside `patient_pii_vault` only.

## Constraints & Verification Boundary
- Do **not** modify anything under `tests/`.
- Do **not** hardcode output reports or static answers — the verifier also generates a fresh randomized synthetic mini-database at test time and invokes your migration pipeline against it.
- Everything must run offline using only packages in `environment/requirements.lock` and Python's standard library.
- Reference verification command: `bash tests/verifier.sh --workspace /app/workspace --report /tmp/report.json`
