# Harbor Task: EMR Zero-Downtime Migration (`clawhunt-16798`)

An Ultra Long Horizon **Harbor-format** backend engineering benchmark task simulating a zero-downtime migration of a multi-campus synthetic Electronic Medical Record (EMR) system from 5 legacy flat tables to a normalized, versioned, clinically safe, financially conserved, and de-identified 15-table v2 model.

- **Task Type:** Large-Scale Migration & Upgrade (`B4 大规模迁移与升级`)
- **Domain:** Healthcare EMR (`医疗 EMR`, 100% synthetic data)
- **Difficulty:** Hard (`困难`)
- **Pinned Base Image:** `python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f`
- **Harbor Build Context:** `environment/` (clean agent image; **never** copies `solution/` or `tests/`)
- **Verifier Reward Output:** `/logs/verifier/reward.txt` (`1.0` = pass, `0.0` = fail)
- **License:** Apache-2.0 + Explicit AI Training/Evaluation/Modification Grant (`LICENSE`, `PROVENANCE.md`)

## Key Engineering Requirements
- **5 Legacy Source Tables** (`legacy_patients`, `legacy_patient_merges`, `legacy_encounters`, `legacy_attachments`, `legacy_billing_claims`) preserved intact alongside **15 Normalized v2 Tables**.
- **Strict MPI Deduplication & Near-Match Collision Guard:** Merges cross-campus rows sharing `synthetic_identity_key` (`555` unique MPIs from `600` rows), never falsely merging `10` distinct same-name/DOB near-match collision pairs.
- **3-Field PII Vault Isolation:** Isolates `phone`, `national_id`, and `home_address` with zero plaintext leakage across both `/reports/clinical-summary` and `/exports/campus-audit` (v1 & v2), `/api/v2/patients/*`, and `clinical_audit_log`.
- **Cross-Campus Allergy–Medication Safety Gate:** Blocks contraindicated medication orders (drug-class cross-reactivity: `Penicillin`, `Sulfa`, `NSAID`/`Ibuprofen`, plus `Peanuts`/`Latex`) across campuses, including unmapped legacy history during backfill, with HTTP `409 Conflict`, or logs immutable `ALLERGY_OVERRIDE` audit records when `override_reason` is supplied.
- **Exact `Decimal` Billing Conservation & 3-Way Attachment Dedup:** Enforces exact integer-cent sum parity (`50654123` cents parseable across 800 claims) and `v2 + dedup_map + quarantine == legacy` across 120 attachments (`100 + 5 + 15`).
- **Online Zero-Downtime Pipeline:** Resumable cursor backfill (`--stage`, `--batch-size`, `--max-batches`, `--resume`), concurrent live API traffic under SQLite WAL + `BEGIN IMMEDIATE`, immutable version chaining, idempotency keys, per-campus legacy/shadow/v2 reads, and lossless rollback. Legacy identity is independent of v2. Offline checks replace only `offline:*` findings, preserving `online:*` evidence.

## Directory Layout
```text
clawhunt-p16798/
├── task.toml                       # Standard Harbor v1 task manifest ([metadata]/[agent]/[environment]/[verifier])
├── instruction.md                  # Exact task specification & CLI/JSON/API contracts
├── README.md                       # This guide
├── LICENSE                         # Apache-2.0 + AI training rights grant
├── PROVENANCE.md                   # Originality, file inventory & SPDX dependency licenses
├── environment/
│   ├── Dockerfile                  # Pinned python:3.13-slim digest, non-root `app`, NO solution/tests
│   ├── docker-compose.yml          # Local service compose file
│   ├── requirements.lock           # Exact pinned Python dependencies (23 packages)
│   ├── seed_data.py                # Deterministic synthetic messy legacy EMR generator
│   └── workspace/                  # Byte-identical mirror of unsolved baseline for Harbor build context
├── workspace/                      # Clean UNSOLVED legacy baseline EMR service
├── solution/
│   ├── solve.sh                    # Idempotent reference solution applier
│   └── patch_files/                # Complete v2 schema, normalizers, safety, dual-write, backfill, shadow_verify
├── tests/
│   ├── verifier.sh                 # Independent Harbor verifier (writes /logs/verifier/reward.txt & JSON report)
│   ├── test.sh                     # Harbor convention entrypoint
│   ├── test_outputs.py             # 30 behavioral, safety, billing, concurrency, rollback, routing, redaction & randomized-seed tests
│   └── mutation/
│       ├── mutation_runner.py      # 24-mutant semantic fault injection harness
│       ├── mutation_report.json    # Actual mutation output (24/24 killed = 100.0%)
│       └── mutation_summary.md     # Human-readable mutation summary
├── milestones/
│   ├── milestones.md               # M1–M5 breakdown & gates
│   ├── dependency_graph.mmd        # Acyclic 9-node, 10-edge Mermaid DAG
│   ├── checkpoints/check_m1..m5.py # Executable milestone checkpoints
│   └── run_metrics.jsonl           # Real UTC timestamp & duration telemetry (no fabricated tokens)
├── audit/
│   ├── dry_run_log.md              # 6-run Docker comparison (Empty, R1/R2 Flash & Pro blind trials, Oracle)
│   ├── run_anticheat_checks.sh     # Adversarial anti-cheat audit harness (6 cases incl. Docker image check)
│   ├── anti_cheat_results.json     # Audit results with per-check evidence and limitations
│   └── anti_cheat_audit.md         # Human-readable anti-cheat report
├── scripts/
│   ├── check_repro.sh              # Dual cold-start SHA-256, Dockerfile cleanliness & workspace sync check
│   ├── run_dry_run_milestones.py   # Runs M1–M5 checkpoints in temp workspace
│   ├── validate_milestones.py      # Kahn topological DAG validator & metric schema checker
│   └── scan_provenance.py          # Secret, host-path, Dockerfile-leak, workspace-sync & SPDX scanner
└── artifacts/                      # Real logs/JSON reports from Docker, blind trials, repro & provenance runs
```

## Verification Summary (Real Executed Results)
| Check | Result | Evidence |
|---|---|---|
| Docker empty baseline, current 30-case suite | `reward = 0.0` (15 failed, 15 pytest errors, `0.72s`) | `artifacts/baseline_report.json`, `artifacts/docker_empty_run.log` |
| Docker reference solution, current 30-case suite | `reward = 1.0` (30 passed, 0 failed, 0 pytest errors, `3.80s`) | `artifacts/solution_report.json`, `artifacts/docker_oracle_run.log` |
| Harbor `0.31.0` CLI, current 30-case suite | `nop = 0.0` (15 failed, 15 pytest errors), `oracle = 1.0` (30/30 passed, `4.00s`); **0 errored Harbor trials** for each | `artifacts/harbor_031_validation.json` |
| Historical Round 1 blind trials, 17-case suite | Flash `0.0` (1/17), Pro `0.0` (1/17), before contract clarification | `audit/dry_run_log.md` |
| Historical Round 2 blind trials, 17-case suite | Flash `1.0` (17/17, 1.45s), Pro `1.0` (17/17, 1.54s) | `artifacts/blind_trial_r2_*_report.json` |
| Semantic mutation testing | **24/24 killed** by behavioral assertions | `tests/mutation/mutation_summary.md` |
| Anti-cheat checks | **6/6 confirmed**: AC01–04 rejected, AC05 hash difference only, AC06 Docker image clean (no `/app/solution` or `/app/tests`) | `audit/anti_cheat_audit.md` |
| Milestones & DAG | **5/5 passed (2.125s)**, 9 nodes / 10 edges, acyclic | Timing: `artifacts/milestone_checkpoints.json`; graph: `artifacts/milestone_validation.json` |
| Determinism & Repro | Seed SHA-256 `a89273f284a97f016ae5bc12c0fe0934835605e560cf959cb88e0c899c818b43` | `artifacts/repro_check.log` |
| Provenance & Leak Scan | `issue_hits = 0`, `dockerfile_answer_leaks = []`, `workspace_env_sync = true`, `passed = true` | `artifacts/provenance_scan.json` |

## Quick Verification Commands
```bash
# 1. Build clean Harbor agent image from environment/
docker build -t clawhunt-p16798-env:latest environment

# 2. Verify empty submission FAILS (reward=0.0). Use the image-owned
# /logs/verifier directory; read the reward before removing the container.
# If bind-mounting logs, ensure the image's non-root app UID can write them.
docker run --rm -v "$(pwd)/tests:/tests:ro" \
  clawhunt-p16798-env:latest bash -c 'bash /tests/test.sh --report /logs/verifier/report.json; rc=$?; cat /logs/verifier/reward.txt; exit "$rc"'

# 3. Verify Oracle reference solution PASSES (reward=1.0, 30/30)
docker run --rm -v "$(pwd)/solution:/solution:ro" -v "$(pwd)/tests:/tests:ro" \
  clawhunt-p16798-env:latest bash -c 'bash /solution/solve.sh --workspace /app/workspace --db /app/data/emr.db && bash /tests/test.sh --report /logs/verifier/report.json && cat /logs/verifier/reward.txt'

# 4. Run native Harbor 0.31.0 nop & oracle evaluations
harbor run -p . -a nop
harbor run -p . -a oracle

# 5. Run 24-mutant suite, 6-check anti-cheat, milestones, repro & provenance scans
python3 tests/mutation/mutation_runner.py
bash audit/run_anticheat_checks.sh
python3 scripts/run_dry_run_milestones.py
python3 scripts/validate_milestones.py --dir milestones --out artifacts/milestone_validation.json
bash scripts/check_repro.sh
python3 scripts/scan_provenance.py --out artifacts/provenance_scan.json
```
