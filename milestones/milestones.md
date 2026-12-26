# Milestone Breakdown — Harbor EMR Zero-Downtime Migration (`#16798`)

| Milestone | Objective | Depends On | Key Checkable Gate | Executable Check |
|---|---|---|---|---|
| **M1** | Expand v2 normalized schema, PII vault, quarantine, checkpoint, shadow-diff, and routing-flag tables while preserving legacy tables | None | All 12 v2 tables + 3 legacy tables exist; 3 campus routing flags seeded in `legacy` with `dual_write_enabled=1` | `milestones/checkpoints/check_m1.py` |
| **M2** | Canonical normalizers, MPI deduplication, PII vault isolation, and atomic idempotent dual-write with immutable version chains | M1 | Cross-campus duplicates share one `mpi_id`; repeated `idempotency_key` does not duplicate; updates append `version_no` | `milestones/checkpoints/check_m2.py` |
| **M3** | Resumable cursor-based backfill (`backfill_v2.py`) with quarantine conservation and zero silent drops | M2 | Partial `--max-batches 2` pauses cleanly; `--resume` finishes without re-reading old rows; rerun adds zero duplicates; `v2 + quarantine == legacy` | `milestones/checkpoints/check_m3.py` |
| **M4** | Shadow-read parity verifier (`shadow_verify.py`) and per-campus cutover/lossless rollback (`NORTH`/`SOUTH`/`EAST`) | M3 | Clean DB yields `diff_count == 0`; injected drift yields exit != 0; writes in `v2` mode mirror to legacy for lossless rollback | `milestones/checkpoints/check_m4.py` |
| **M5** | Full backwards-compatible v1/v2 API suite, de-identified clinical summary, concurrency safety, and randomized seed anti-cheat | M4 | `tests/verifier.sh` returns 0 (14/14 tests passed); zero plaintext PII leaked; dynamic random-seed migration passes | `milestones/checkpoints/check_m5.py` |
