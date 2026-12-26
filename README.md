# Harbor Task: EMR Zero-Downtime Migration (`clawhunt-16798`)

An Ultra Long Horizon **Harbor-format** backend engineering benchmark task simulating a zero-downtime migration of a multi-campus synthetic Electronic Medical Record (EMR) system from legacy flat tables to a normalized, versioned, de-identified v2 model.

- **Task Type:** Large-Scale Migration & Upgrade (`B4 大规模迁移与升级`)
- **Domain:** Healthcare EMR (`医疗 EMR`, 100% synthetic data)
- **Difficulty:** Hard (`困难`)
- **License:** Apache-2.0 + Explicit AI Training/Evaluation/Modification Grant (`LICENSE`, `PROVENANCE.md`)

## Directory Layout
```text
clawhunt-p16798/
├── task.toml                       # Harbor task metadata
├── instruction.md                  # Engineering task specification
├── README.md                       # This guide
├── LICENSE                         # Apache-2.0 + AI training rights grant
├── PROVENANCE.md                   # Originality, file provenance & dependency licenses
├── environment/
│   ├── Dockerfile                  # Non-root container image definition
│   ├── docker-compose.yml          # Local service compose file
│   ├── requirements.lock           # Exact pinned Python dependencies
│   └── seed_data.py                # Deterministic synthetic messy legacy EMR generator
├── workspace/                      # Clean UNSOLVED legacy baseline EMR service
│   ├── emr_service/app/
│   └── scripts/concurrent_traffic.py
├── solution/
│   ├── solve.sh                    # Idempotent reference solution applier
│   └── patch_files/                # Complete v2 schema, normalizers, dual-write, backfill, shadow_verify
├── tests/
│   ├── verifier.sh                 # Independent grading verifier (with JSON report)
│   ├── test.sh                     # Harbor convention alias
│   ├── test_outputs.py             # 14 behavioral, concurrency, rollback & anti-cheat tests
│   └── mutation/
│       ├── mutation_runner.py      # 14-mutant semantic fault injection harness
│       ├── mutation_report.json    # Actual mutation testing output (14/14 killed)
│       └── mutation_summary.md     # Human-readable mutation summary
├── milestones/
│   ├── milestones.md               # M1–M5 breakdown & gates
│   ├── dependency_graph.mmd        # Acyclic Mermaid DAG
│   ├── checkpoints/check_m1..m5.py # Executable milestone checkpoints
│   └── run_metrics.jsonl           # Timestamp, duration, wait & estimated token logs
├── audit/
│   ├── dry_run_log.md              # Real isolated M1–M5 trial run record
│   ├── run_anticheat_checks.sh     # Adversarial anti-cheat audit harness (5 cases)
│   ├── anti_cheat_results.json     # Actual audit JSON output
│   └── anti_cheat_audit.md         # Human-readable anti-cheat report
├── scripts/
│   ├── check_repro.sh              # Dual cold-start SHA-256 determinism & Harbor check
│   ├── run_dry_run_milestones.py   # Runs M1–M5 trial in temp workspace
│   ├── validate_milestones.py      # Kahn topological DAG validator & metric checker
│   └── scan_provenance.py          # Secret/API-key/PII & SPDX coverage scanner
└── artifacts/                      # Actual logs/JSON reports from verification runs
```

## Quick Verification Commands
```bash
# 1. Confirm baseline (unmodified workspace) FAILS
bash tests/verifier.sh --workspace workspace --report artifacts/baseline_report.json

# 2. Apply reference solution to an isolated copy & confirm verifier PASSES (14/14)
TMP="$(mktemp -d)" && cp -R workspace "$TMP/workspace"
python3 environment/seed_data.py --db "$TMP/emr.db" --seed 20261226
bash solution/solve.sh --workspace "$TMP/workspace" --db "$TMP/emr.db"
bash tests/verifier.sh --workspace "$TMP/workspace" --report artifacts/solution_report.json
rm -rf "$TMP"

# 3. Run 14-mutant semantic mutation suite
python3 tests/mutation/mutation_runner.py

# 4. Run milestone DAG validator, dry-run audit, anti-cheat audit, repro & provenance scans
python3 scripts/run_dry_run_milestones.py
python3 scripts/validate_milestones.py --dir milestones
bash audit/run_anticheat_checks.sh
bash scripts/check_repro.sh
python3 scripts/scan_provenance.py
```

## Acceptance Criteria Mapping
1. **Complete & stably reproducible Harbor environment:** `task.toml`, `instruction.md`, `environment/`, `workspace/`, `solution/`, `tests/` + `scripts/check_repro.sh`.
2. **Reference solution passes; empty submission fails:** `artifacts/baseline_report.json` (`FAILED`, exit 1) vs `artifacts/solution_report.json` (`PASSED`, 14/14, exit 0).
3. **Mutation testing verified with results:** `tests/mutation/mutation_report.json` & `mutation_summary.md` (**14/14 killed = 100.0%**).
4. **Milestones, DAG & checkpoints:** `milestones/` + `scripts/validate_milestones.py`.
5. **Model trial run & anti-cheat audit:** `audit/dry_run_log.md`, `audit/anti_cheat_results.json`, `audit/anti_cheat_audit.md`.
6. **Provenance & license grant:** `LICENSE`, `PROVENANCE.md`, `artifacts/provenance_scan.json`.
