# Milestone Breakdown — Multi-Campus EMR Zero-Downtime Migration (`#16798`)

| Milestone | Objective | Depends On | Key Checkable Gate | Executable Check |
|---|---|---|---|---|
| **M1** | Expand all 15 v2 tables alongside 5 legacy tables; seed 3 campus routing flags (`legacy`, `dual_write_enabled=1`) | None | 20 tables exist; 3 campus routing flags seeded | `milestones/checkpoints/check_m1.py` |
| **M2** | Strict MPI deduplication (no near-match false merge), 3-field PII vault, immutable version chain, idempotency, and cross-campus allergy–medication `409` gate | M1 | `mpi_patients == COUNT(DISTINCT synthetic_identity_key)`; vault has zero plaintext `phone`/`national_id`/`home_address`; cross-campus Amoxicillin vs Penicillin blocked with `409` | `milestones/checkpoints/check_m2.py` |
| **M3** | Resumable cursor-based backfill across 4 source tables (`patients`, `encounters`, `attachments` 3-way dedup, `billing_claims` exact `Decimal` cents) | M2 | Checkpoints exist for all 4 jobs; zero silent drops; exact integer-cent sum parity | `milestones/checkpoints/check_m3.py` |
| **M4** | Shadow-read parity verifier (`shadow_verify.py`) and per-campus cutover/lossless rollback (`NORTH`/`SOUTH`/`EAST`) | M3 | `diff_count == 0` on clean DB; injected drift exits non-zero; `v2` writes mirror back to legacy | `milestones/checkpoints/check_m4.py` |
| **M5** | Full verifier gate (30/30 tests, dual exports de-identification, online concurrent backfill, randomized seed anti-cheat) | M4 | `bash tests/test.sh` exits `0` and verifies `reward.txt = 1.0` (temporary reward path locally) | `milestones/checkpoints/check_m5.py` |

The separate 24-mutant audit is not part of M5. See `artifacts/milestone_checkpoints.json` for elapsed times and `artifacts/milestone_validation.json` for DAG and metrics validation.
