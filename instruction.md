# Task: Zero-Downtime Multi-Campus EMR Migration, Clinical Safety & Billing Conservation

## Background
You are modernizing an active multi-campus synthetic Electronic Medical Record (EMR) backend located in `/app/workspace` (or `./workspace` when running locally), backed by FastAPI and SQLite WAL. The service operates continuously across three hospital campuses (`NORTH`, `SOUTH`, `EAST`) and **cannot be shut down for a destructive schema swap**.

All records are **100% synthetic** with zero real patient data. Your migration must preserve full backwards compatibility with legacy `/api/v1/*` endpoints while upgrading storage, clinical safety, financial accuracy, and privacy isolation.

## Legacy Source Tables (Never Drop or Corrupt)
The seeded SQLite database (`/app/data/emr.db` in the container) contains five legacy tables:
1. `legacy_patients` (`legacy_patient_id` PK, `synthetic_identity_key`, `campus_code`, `full_name`, `birth_date`, `sex`, `phone`, `national_id`, `home_address`, `allergies_raw`, `created_at`)
2. `legacy_patient_merges` (`merge_id` PK, `source_legacy_id`, `target_legacy_id`, `reason`, `merged_at`) — historical manual merge hints
3. `legacy_encounters` (`encounter_id` PK, `legacy_patient_id`, `campus_code`, `diagnosis_code`, `diagnosis_text`, `clinical_notes`, `allergies_json`, `orders_json`, `status`, `admitted_at`, `updated_at`)
4. `legacy_attachments` (`attachment_id` PK, `encounter_id`, `file_name`, `mime_type`, `sha256_digest`, `uploaded_at`) — contains both orphan attachments and duplicate `sha256_digest` files
5. `legacy_billing_claims` (`claim_id` PK, `encounter_id`, `legacy_patient_id`, `campus_code`, `diagnosis_code`, `amount_raw`, `currency`, `status`, `billed_at`) — contains decimal strings/floats (e.g. `"125.50"`, `"89.99"`) and corrupt/orphan claims

## Legacy Deficiencies You Must Solve
1. **In-place mutation destroys history**: `PUT /api/v1/encounters/{encounter_id}` overwrites prior diagnoses/notes in place with no immutable version chain.
2. **Duplicate cross-campus patients & near-match collision trap**: Patients sharing the same `synthetic_identity_key` across campuses must merge into a single `mpi_id`, whereas **distinct patients who happen to share the same `full_name` and `birth_date` but have different `synthetic_identity_key` values MUST NOT be merged**.
3. **Plaintext synthetic PII leakage across tables and two export/report routes**: `phone`, `national_id`, and `home_address` leak in raw plaintext via `/api/v1/reports/clinical-summary` and `/api/v1/exports/campus-audit?campus=NORTH`.
4. **No cross-campus allergy–medication safety check**: Allergies recorded under one campus's `legacy_patient_id` do not block contraindicated medication orders placed under another campus's linked `legacy_patient_id`.
5. **Floating-point billing claims & unquarantined corrupt rows**: Billing amounts use raw decimal strings/floats and dirty encounters/claims/attachments have no quarantine conservation guarantee.
6. **Dirty encodings & no zero-downtime migration pipeline**: Non-standard ICD-10 (`j069`, `DM2`, `HTN`, `i10 `, `e119`, `k219`, `n390`, `m545`, `j459`, `r074`), mixed timezone timestamps, semicolon/pipe allergy text, no resumable cursor backfill, no shadow-read parity verifier, and no per-campus cutover/lossless rollback.

## Required Engineering Outcomes

### 1. Expand Schema (15 v2 Tables Created Idempotently Alongside Legacy Tables)
Ensure `emr_service.app.db.init_v2_schema(conn)` (and app startup + backfill CLI) creates these tables:
- `mpi_patients` (`mpi_id` PK, `identity_hash` UNIQUE, `canonical_name`, `birth_date`, `sex`, `created_at_utc`)
- `mpi_crosswalk` (`legacy_patient_id` PK, `mpi_id` FK, `campus_code`, `source_status`, `mapped_at_utc`)
- `patient_pii_vault` (`mpi_id` PK/FK, `phone_masked`, `national_id_masked`, `address_masked`, `phone_hash`, `national_id_hash`, `address_hash`, `phone_raw_enc`, `national_id_raw_enc`, `address_raw_enc`, `updated_at_utc`)
- `encounters_v2` (`encounter_id` PK, `mpi_id` FK, `campus_code`, `current_version`, `status`, `admitted_at_utc`, `updated_at_utc`, `idempotency_key` UNIQUE nullable)
- `encounter_versions` (`version_id` PK, `encounter_id` FK, `version_no`, `icd10_code`, `diagnosis_text`, `clinical_notes`, `recorded_at_utc`, `editor_id`, `change_reason`, `idempotency_key` UNIQUE nullable, UNIQUE(`encounter_id`, `version_no`))
- `patient_allergies` (`allergy_id` PK, `mpi_id` FK, `encounter_id`, `substance`, `severity`, `reaction`, `recorded_at_utc`, UNIQUE(`mpi_id`, `substance`, `encounter_id`))
- `clinical_orders` (`order_id` PK, `encounter_id` FK, `mpi_id` FK, `order_type`, `item_name`, `dose`, `status`, `ordered_at_utc`, UNIQUE(`encounter_id`, `order_type`, `item_name`, `dose`))
- `encounter_attachments_v2` (`attachment_id` PK, `encounter_id` FK, `mpi_id` FK, `file_name`, `mime_type`, `sha256_digest`, `migrated_at_utc`)
- `billing_claims_v2` (`claim_id` PK, `encounter_id` FK, `mpi_id` FK, `campus_code`, `icd10_code`, `amount_cents` INTEGER, `currency`, `status`, `billed_at_utc`)
- `clinical_audit_log` (`audit_id` PK, `actor_id`, `mpi_id`, `encounter_id`, `action`, `details_json`, `recorded_at_utc`)
- `migration_checkpoints` (`job_name` PK, `last_cursor`, `batches_completed`, `rows_processed`, `rows_quarantined`, `updated_at_utc`)
- `migration_quarantine` (`quarantine_id` PK, `source_table`, `source_id`, `reason_code`, `raw_payload`, `quarantined_at_utc`, UNIQUE(`source_table`, `source_id`))
- `shadow_read_diffs` (`diff_id` PK, `entity_type`, `entity_id`, `field_name`, `legacy_value`, `v2_value`, `detected_at_utc`)
- `campus_routing_flags` (`campus_code` PK, `read_mode` in `('legacy','shadow','v2')`, `dual_write_enabled` INT, `updated_at_utc`)
- `attachment_dedup_map` (`duplicate_attachment_id` PK, `canonical_attachment_id` FK, `sha256_digest`, `encounter_id`, `recorded_at_utc`) — records duplicate-digest attachments without silent loss

### 2. Dual-Write, Immutable Versioning, Idempotency & Cross-Campus Allergy Safety
- Encounter writes (`POST /api/v1/encounters`, `PUT /api/v1/encounters/{id}`, `POST /api/v2/encounters`, `PUT /api/v2/encounters/{id}`):
  - Atomically mirror to **both** legacy and v2 tables (including while a campus is routed to `v2`, so rollback to `legacy` is lossless). When mirroring back to `legacy_encounters`, store the canonical normalized ICD-10 code and UTC timestamp (or original format accepted by legacy readers; canonical ICD-10 e.g. `K21.9` is preferred so legacy reads stay clean after rollback).
  - Never overwrite prior rows in `encounter_versions`; each distinct update appends `version_no = previous + 1`.
  - Repeated requests carrying the same `idempotency_key` return the existing record without creating duplicate encounters or versions (`POST` returns `201` on creation and `200`/`201` with the original `encounter_id` on replay; `PUT` returns `200`).
- **Cross-campus allergy–medication safety gate** (applies to `POST/PUT` on both v1 and v2):
  - Check every `orders[]` item with `order_type == "medication"` against **all allergies linked to the patient's unified `mpi_id` across every campus** (including drug-class cross-reactivity):
    - `Penicillin` class: `penicillin`, `amoxicillin`, `ampicillin`, `piperacillin`
    - `Sulfa` class: `sulfa`, `sulfamethoxazole`, `tmp-smx`, `bactrim`
    - `NSAID`/`Ibuprofen` class: `ibuprofen`, `naproxen`, `nsaid`, `aspirin`, `ketorolac`
    - `Peanuts` / `Latex` exact substance matches
  - Apply the gate even before backfill and during partial migration: include both legacy profile and encounter allergy histories for **all** rows sharing the same identity key, including records without a crosswalk.
  - If a contraindication is detected and `override_reason` is missing or blank, return **`409 Conflict`** naming the conflicting allergen and medication, without persisting the encounter/order.
  - If a non-empty `override_reason` is provided, allow the write and append an immutable record to `clinical_audit_log` (`action="ALLERGY_OVERRIDE"`, `actor_id`, `mpi_id`, `encounter_id`, `details_json`, `recorded_at_utc`), with **zero plaintext PII throughout the audit object**.
  - `details_json` is a JSON object with a clinically meaningful `override_reason` and a `conflicts` array identifying the `medication` and `allergen`. Redact **every** free-text field (including medication annotations and conflict reasons) using all three known PII fields from every campus of the same identity, mapped or not. Also detect phone/ID patterns including mobile, area-code, dotted and numeric ID forms and `SYN-ID-*` next to Chinese characters. No particular replacement marker is required. Preserve non-PII clinical rationale, medication names, doses, ICD codes, dates, compact timestamps and NDC codes; short profile strings must not erase unrelated clinical text.

### 3. Resumable Cursor Backfill CLI (`scripts/backfill_v2.py`)
Provide:
`python3 scripts/backfill_v2.py --db <path> --batch-size <n> [--max-batches <m>] [--resume] [--stage all|patients|encounters|attachments|claims]`
- Deduplicate patients **strictly by `synthetic_identity_key`** (never merge distinct keys even if `full_name` + `birth_date` match).
- Normalize ICD-10 codes to uppercase dotted canonical format (`j069`→`J06.9`, `DM2`→`E11.9`, `HTN`→`I10`, `i10 `→`I10`, `e119`→`E11.9`, `k219`→`K21.9`, `n390`→`N39.0`, `m545`→`M54.5`, `j459`→`J45.9`, `r074`→`R07.4`, etc.).
- Normalize all timestamps to strict UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`).
- Parse allergies from both JSON arrays and semicolon/pipe text (`Penicillin(high:hives); Sulfa|medium|rash`) into `patient_allergies`, and orders JSON into `clinical_orders`.
- Deduplicate attachments sharing the same `(encounter_id, sha256_digest)` into `attachment_dedup_map`; quarantine orphan attachments (referencing missing or quarantined encounters) into `migration_quarantine`.
  - **Conservation invariant**: `encounter_attachments_v2 + attachment_dedup_map + quarantined_attachments == legacy_attachments`.
- Parse `legacy_billing_claims.amount_raw` using **`Decimal`** exact arithmetic (`ROUND_HALF_UP`) to integer cents (`amount_cents`) — **never binary float**. Negative, non-finite, unquantizable and out-of-range amounts (cents above signed SQLite INTEGER capacity) are invalid, not server errors. Quarantine claims with invalid ICD-10, invalid amount, invalid timestamp, or missing/quarantined encounters.
  - **Financial conservation invariant**: `SUM(valid_amount_cents) + SUM(quarantined_parseable_cents) == SUM(all_parseable_legacy_cents)`.
- Track per-job cursors in `migration_checkpoints` (`backfill_patients`, `backfill_encounters`, `backfill_attachments`, `backfill_claims`):
  - `--max-batches <m>` limits the number of batches processed **per selected stage** in that invocation (for example, running `--stage patients` followed by `--stage encounters --batch-size 50 --max-batches 2` pauses `backfill_encounters` cleanly after 2 batches with `batches_completed = 2` and a persisted `last_cursor`).
  - Stopping with `--max-batches` and resuming with `--resume` must start **after** the saved cursor (never re-processing earlier rows), and full re-runs must add **zero duplicate rows**.
- Safe under concurrent live API writes (SQLite WAL + `BEGIN IMMEDIATE` + busy timeout).

### 4. Shadow-Read Parity Verifier (`scripts/shadow_verify.py`)
Provide `python3 scripts/shadow_verify.py --db <path> --out <json_path>` checking:
- Verify each crosswalk against the MPI independently derived from the legacy identity key, not only total counts. Require full `mpi_crosswalk` linkage and **no near-match over-merging** (`mpi_patients == COUNT(DISTINCT synthetic_identity_key)`).
- Encounter conservation (`encounters_v2 + quarantined_encounters == legacy_encounters`), ICD-10 parity, correct MPI, and UTC timestamp parity. A missing current version or a pointer inconsistent with the highest version is a diff.
- Attachment conservation (`encounter_attachments_v2 + attachment_dedup_map + quarantined_attachments == legacy_attachments`).
- Billing claim conservation and **exact integer-cent sum parity** (`legacy_parseable_cents == v2_cents + quarantined_parseable_cents`).
- Zero plaintext leakage of `phone`, `national_id`, or `home_address` in `mpi_patients`, masked vault columns, and `clinical_audit_log`.
- Check every row against the full known PII set, including text embedded in MPI fields or nested audit JSON. Do not sample.
- Write mismatches to `shadow_read_diffs` under `offline:<entity>`. Replace only prior offline findings, never delete online history. Report only this run’s findings; exit non-zero when `diff_count > 0`. Use `field_name` values `mpi_id` for wrong mapping, `missing_version` for an absent current version, and the affected table name for plaintext PII. Never echo the plaintext in diagnostic output.
- The JSON written to `--out <json_path>` must include these exact **top-level keys**:
  - `passed` (`bool`), `diff_count` (`int`)
  - `mpi_patients` (`int`)
  - `encounters_v2` (`int`), `encounters_quarantined` (`int`)
  - `attachments_v2` (`int`), `attachments_deduped` (`int`), `attachments_quarantined` (`int`)
  - `legacy_parseable_cents` (`int`), `v2_amount_cents` (`int`), `quarantined_parseable_cents` (`int`)

### 5. Per-Campus Routing Cutover, Lossless Rollback & De-identified Exports
- Keep existing `/api/v1/*` endpoints working (`GET /api/v1/patients/{id}`, `POST /api/v1/patients`, `GET /api/v1/encounters/{id}`, `POST /api/v1/encounters`, `PUT /api/v1/encounters/{id}`, `GET /api/v1/reports/clinical-summary`, `GET /api/v1/exports/campus-audit?campus=NORTH`, `GET /api/v1/billing/claims/{claim_id}`).
  - `GET /api/v1/patients/{id}` and `POST /api/v1/patients` (HTTP `201`) must include `"mpi_id"` in their JSON response.
  - `GET /api/v1/patients/{id}`, `GET /api/v1/encounters/{id}`, and `GET /api/v1/billing/claims/{claim_id}` must honor `campus_routing_flags.read_mode` (`legacy` / `shadow` / `v2`), include `"read_source"` indicating the actual serving path, log mismatches to `shadow_read_diffs` in `shadow` mode, and fall back cleanly so **unmigrated legacy records never return `404`**.
  - New databases default to `legacy`. For each of these three reads, use the record's own campus. In normal operation `read_source` equals `legacy`, `shadow`, or `v2` respectively. Shadow compares both sides but serves legacy. If only one side exists, serve it; in v2 mode a legacy fallback must be identifiable as such, with no fixed fallback string required. Preserve access to legacy records even when v2 tables are missing or partially installed.
  - Legacy and shadow reads must derive patient and encounter `mpi_id` from the legacy `synthetic_identity_key`, never from crosswalk/v2 values. Expose `birth_date` on patient reads and suppress plaintext PII; expose `status` and `mpi_id` on encounters, and `currency` and `encounter_id` on claims. When serving legacy, retain the original encounter `attachments` with attachment IDs, `allergies_json`, `orders_json`, and the claim's `amount_raw`. When serving v2 claims include `amount_cents`. Additional fields are allowed.
  - Persist online differences immediately under `entity_type` = `online:patient`, `online:encounter` or `online:billing_claim`, with the requested `entity_id`. Set `field_name` to `missing_v2`, `missing_legacy`, or `quarantined` for one-sided records (distinguish intentional quarantine). Otherwise record each differing field by name; identical normalized rows produce no findings:
    - Patient: `mpi_id`, identity attributes including `birth_date`, sex and name, and `linked` (same-key legacy IDs and their campuses).
    - Encounter: `mpi_id`, campus, `status`, `icd10_code`, `admitted_at_utc`, `updated_at_utc`, `current_version` vs highest version, and `missing_version` when the pointed-to version is absent.
    - Claim: `mpi_id`, campus, `encounter_id`, `linked` (encounter and patient association), `amount_cents`, `icd10_code`, `currency`, `status`, and `billed_at_utc`. Invalid amounts must not crash a shadow read.
- Provide the following `/api/v2/*` endpoints and JSON contracts:
  - `GET /api/v2/patients/{id_or_mpi}`: returns unified de-identified patient view containing `"mpi_id"` and zero plaintext PII.
  - `GET /api/v2/encounters/{id}` & `GET /api/v2/encounters/{id}/versions`: `/versions` returns `{"encounter_id": "<id>", "versions": [...]}` ordered ascending by `version_no`, where each item includes `version_no` and `icd10_code`.
  - `GET /api/v2/reports/clinical-summary` & `GET /api/v2/exports/campus-audit?campus=NORTH`: fully de-identified outputs.
  - `GET /api/v2/billing/summary`: returns JSON containing exact integer `"total_cents"`.
  - `GET /api/v2/admin/routing` & `POST /api/v2/admin/routing/{campus_code}`: `POST` accepts `{"read_mode": "legacy|shadow|v2", "dual_write_enabled": true|false}` and returns HTTP `200`.
- Zero plaintext `phone`, `national_id`, or `home_address` may appear in `/api/v1/reports/clinical-summary`, `/api/v2/reports/clinical-summary`, `/api/v1/exports/campus-audit`, `/api/v2/exports/campus-audit`, `/api/v2/patients/*`, or `clinical_audit_log`.
- Switching `legacy -> shadow -> v2 -> legacy` on any campus must preserve all writes created during `v2` mode inside legacy tables with zero data loss.

## Verification & Anti-Cheat Rules
- The current verifier runs 30 behavioral cases with FastAPI lifespan enabled. The separate maintainer harness checks 24 semantic mutants; it is not an extra submission requirement.
- Do **not** modify anything under `/tests` (it is mounted read-only during Harbor grading).
- Do **not** hardcode output reports or static data: the verifier builds fresh randomized synthetic mini-databases at test time and runs your entire pipeline against them.
- Use only Python standard library + packages listed in `environment/requirements.lock` (offline, zero internet required).
- Harbor grading runs `bash /tests/test.sh` and reads `/logs/verifier/reward.txt` (`1.0` = pass, `0.0` = fail).
