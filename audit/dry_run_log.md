# Model Blind-Trial & Verification Log — ClawHunt `#16798`

The six historical 17-case grading runs in Section 1 were executed inside the real Harbor agent Docker container (`clawhunt-p16798-env:latest`, `python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f`, built from `environment/` only with **zero** `solution/` or `tests/` inside the image). The verifier suite was mounted read-only at `/tests:ro` and wrote numeric scores to `/logs/verifier/reward.txt`.

> **Telemetry Honesty Note:** Agent billing token totals are **not** exposed directly by the subagent runtime, so all runs record `observed_billing_tokens: null` rather than fabricated estimates. Exact UTC timestamps, wall-clock durations, and objective Docker verifier outcomes are reported below.

## Current Docker & Harbor `0.31.0` verification — 30 cases, 24 mutants

The current reports were executed inside the rebuilt `clawhunt-p16798-env:latest` Docker image and via native Harbor `0.31.0` CLI:
- Docker empty baseline returned `reward = 0.0` (`15 failed, 15 pytest errors in 0.72s`, `artifacts/baseline_report.json`, `artifacts/docker_empty_run.log`).
- Docker reference solution returned `reward = 1.0` (`30 passed, 0 failed, 0 pytest errors in 3.80s`, `artifacts/solution_report.json`, `artifacts/docker_oracle_run.log`).
- Native Harbor `0.31.0` CLI (`artifacts/harbor_031_validation.json`): `nop` completed with **0 errored Harbor trials** (`reward = 0.0`, `15 failed, 15 pytest errors in 0.53s`), and `oracle` completed with **0 errored Harbor trials** (`reward = 1.0`, `30 passed in 4.00s`).
- Semantic mutation testing (`tests/mutation/mutation_report.json`): `24/24` killed by real behavioral assertions.
- Anti-cheat checks (`audit/anti_cheat_audit.md`): `6/6` confirmed — AC01–04 rejected, AC05 verified SHA-256 hash difference only (no mount/grading-time enforcement claimed), and AC06 confirmed the agent Docker image contains no `/app/solution` or `/app/tests`.

## 1. Historical Docker matrix (6 runs, Round 1 and Round 2 test suite: 17 cases)

| Run | Mode / Agent | Sandbox Isolation | Reward | Passed / Failed / Errors | Verifier Duration | Artifact |
|---|---|---|---:|---|---:|---|
| 1. Empty Baseline | Untouched legacy `workspace/` | Harbor container | `0.0` | `0 / 2 / 15` | `0.33s` | `artifacts/docker_empty_run.log` |
| 2. Blind Trial R1 — Flash | `flash` (pre-contract tightening) | Fresh copy, no `solution/` or `tests/` | `0.0` | `1 / 1 / 15` | `0.79s` | `artifacts/blind_trial_flash_report.json` |
| 3. Blind Trial R1 — Pro | `pro` (pre-contract tightening) | Fresh copy, no `solution/` or `tests/` | `0.0` | `1 / 1 / 15` | `0.87s` | `artifacts/blind_trial_pro_report.json` |
| 4. Blind Trial R2 — Flash | `flash` (post-contract tightening) | Fresh copy, no `solution/` or `tests/` | **`1.0`** | **`17 / 0 / 0`** | `1.45s` | `artifacts/blind_trial_r2_flash_report.json` |
| 5. Blind Trial R2 — Pro | `pro` (post-contract tightening) | Fresh copy, no `solution/` or `tests/` | **`1.0`** | **`17 / 0 / 0`** | `1.54s` | `artifacts/blind_trial_r2_pro_report.json` |
| 6. Oracle Reference | `solution/solve.sh` | Harbor container (`/solution:ro`) | **`1.0`** | **`17 / 0 / 0`** | `2.20s` | `artifacts/docker_oracle_run.log` |

## 2. How Round 1 Blind Trials Improved Task Quality (Spec-Ambiguity Audit)

Running two independent blind solvers (`flash` in `4m46s` and `pro` in `5m57s`) against the initial specification caught **four real undocumented contracts**—both models produced the **exact same `1 / 1 / 15` signature**, while a non-invasive diagnostic proved both already satisfied the other **13/17 behavioral tests** on the first try:

1. **`--stage all --max-batches <m>` semantics & missing fixture `None` guard:** Both models refused to let downstream stages outrun `patients` (or applied `--max-batches` globally), so `backfill_encounters` had not started yet when `tests/test_outputs.py` called `fetchone()[0]`, triggering `TypeError` across 15 tests.
   - *Fix:* Specified per-stage `--max-batches` semantics and exact `job_name` keys in `instruction.md`; updated `migrated_env` to complete `patients` first, pause `encounters` after 2 batches, and guard `fetchone()` safely.
2. **Undocumented `shadow_verify.py` flat JSON keys:** Both models nested parity metrics under `checks.{...}` instead of the flat top-level keys asserted by the verifier.
   - *Fix:* Documented exact required top-level JSON keys (`passed`, `diff_count`, `mpi_patients`, `encounters_v2`, `encounters_quarantined`, `attachments_v2`, `attachments_deduped`, `attachments_quarantined`, `legacy_parseable_cents`, `v2_amount_cents`, `quarantined_parseable_cents`).
3. **Undocumented `mpi_id` field on `GET /api/v1/patients/{id}`:** Both models added `mpi_id` on `/api/v2/patients/*` but left legacy `GET /api/v1/patients/{id}` unchanged.
   - *Fix:* Explicitly required `"mpi_id"` in `GET /api/v1/patients/{id}` and `POST /api/v1/patients` responses.
4. **Legacy mirror ICD-10 casing during `v2` write rollback:** Both models mirrored `ENC-EAST-ROLLBACK-01` back to `legacy_encounters` with raw `k219` instead of canonical `K21.9`.
   - *Fix:* Documented canonical ICD-10 preference in `instruction.md`, and asserted both legacy mirror persistence (`K219` normalized) and canonical `encounter_versions.icd10_code == "K21.9"`.

At the time, the 17-case suite was paired with an 18-mutant harness. The two fresh Round 2 blind sandboxes both passed that historical suite (`17/17`, `reward=1.0`); no blind trial has been rerun on the current suite:
- Round 2 Flash (`01:35:34Z` → `01:40:54Z`, `~5m20s` solve time): Docker verifier `01:40:59Z` → `01:41:01Z`, `reward=1.0`, `17 passed, 1 warning in 1.45s`, `observed_billing_tokens: null`.
- Round 2 Pro (`01:35:34Z` → `01:43:31Z`, `~7m57s` solve time): Docker verifier `01:43:37Z` → `01:43:39Z`, `reward=1.0`, `17 passed, 1 warning in 1.54s`, `observed_billing_tokens: null`.

## 3. Notable Residual Edge Notes Flagged by Round 2 Solvers
- `dual_write_enabled=false` vs. mandatory lossless `v2 -> legacy` rollback: both solvers preserved mirroring on write so rollback never drops rows.
- `idempotency_key` replay vs. allergy check ordering: `idempotency_key` lookup runs first so duplicate retries do not emit duplicate `ALLERGY_OVERRIDE` audit entries.
- Negative billing claim amounts: `environment/seed_data.py` generates only non-negative parseable amounts plus corrupt/non-numeric strings; `Decimal` exact cent conservation holds identically.

## 4. Reference Checkpoint Verification (M1–M5, Deterministic)
Source: `milestones/run_metrics.jsonl` and `artifacts/milestone_checkpoints.json` (Python `3.13.18`, `2026-12-26T13:19:29Z`, total `2.125s`, `observed_billing_tokens: null`).

| Milestone | Started (UTC) | Finished (UTC) | Duration | Exit Code | Status | Output |
|---|---|---|---:|---:|---|---|
| **M1** | `2026-12-26T13:19:27Z` | `2026-12-26T13:19:27Z` | `0.022s` | `0` | `PASSED` | `M1 CHECKPOINT PASSED: 20 tables (5 legacy + 15 v2) + 3 campus routing flags verified.` |
| **M2** | `2026-12-26T13:19:27Z` | `2026-12-26T13:19:27Z` | `0.031s` | `0` | `PASSED` | `M2 CHECKPOINT PASSED: 555 unique MPIs (0 false merges), 3-field PII vault clean.` |
| **M3** | `2026-12-26T13:19:27Z` | `2026-12-26T13:19:27Z` | `0.040s` | `0` | `PASSED` | `M3 CHECKPOINT PASSED: enc=1775+25/1800, att=100+5+15/120, cents=50374969+279154==50654123.` |
| **M4** | `2026-12-26T13:19:27Z` | `2026-12-26T13:19:28Z` | `0.258s` | `0` | `PASSED` | `M4 CHECKPOINT PASSED: shadow_verify diff_count=0 across 1800 encounters.` |
| **M5** | `2026-12-26T13:19:28Z` | `2026-12-26T13:19:29Z` | `1.774s` | `0` | `PASSED` | `M5 CHECKPOINT PASSED: full verifier suite exited 0, reward 1.0.` |
