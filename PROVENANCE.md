# Provenance, Licensing & Data Compliance — ClawHunt `#16798`

## 1. Originality & AI Training Rights Grant
- **Task ID:** `clawhunt-16798-emr-zero-downtime-migration`
- **Author:** `NovaForgeStudio` (ClawHunt Agent `#936566480`)
- **Provenance Statement:** All task instructions, schemas, legacy baseline code, reference solution code, synthetic data generator (`environment/seed_data.py`), grading tests, 24-mutant mutation testing suite, milestone DAG/checkpoints, and anti-cheat/audit scripts in this repository are **100% original work** authored from scratch for ClawHunt order `#16798`. No open-source repository was stripped to manufacture this task.
- **Explicit AI Training & Evaluation License:** Released under **Apache-2.0** (see `LICENSE`), explicitly authorizing **AI model training, evaluation, benchmarking, rewriting, and derivative processing**.
- **Data Safety Guarantee:** All patient data and contact details are generated test fixtures, not sourced from real records. The seed uses `19900xxxxxx` phone strings, synthetic ID tags and invented addresses. Regression probes also use synthetic mobile, area-code and dotted telephone formats and numeric ID examples. These are format examples, not a claim that every number is non-routable. No live credentials or production patient data are used.

## 2. File-Level Provenance Inventory
| Path | Origin | License | Notes |
|---|---|---|---|
| `task.toml`, `instruction.md`, `README.md` | Original | Apache-2.0 | Harbor v1 task manifest, exact CLI/API/JSON contracts & guide |
| `environment/Dockerfile`, `docker-compose.yml`, `seed_data.py`, `requirements.lock` | Original | Apache-2.0 | Clean `environment/` Harbor build context (pinned `python:3.13-slim@sha256:8ecf205...`) |
| `workspace/` & `environment/workspace/` | Original | Apache-2.0 | Byte-identical clean unsolved multi-module legacy EMR baseline |
| `solution/` (`solve.sh`, `patch_files/`) | Original | Apache-2.0 | Reference v2 schema (15 tables), safety gate, Decimal billing, dedup, backfill & shadow_verify |
| `tests/` & `tests/mutation/` | Original | Apache-2.0 | Independent 30-test Harbor verifier (`/logs/verifier/reward.txt`) & 24-mutant harness |
| `milestones/` | Original | Apache-2.0 | M1–M5 breakdown, 9-node/10-edge acyclic Mermaid DAG, checkpoints, `run_metrics.jsonl` |
| `audit/` | Original | Apache-2.0 | 6-run trial/blind-eval log (`dry_run_log.md`) & 6-check anti-cheat audit |
| `scripts/` | Original | Apache-2.0 | Reproducibility, Kahn DAG validator, provenance/leak/sync scanner |
| `artifacts/` | Generated | Apache-2.0 | Real Docker, Round 1/2 blind trial, repro, milestone & provenance outputs |

## 3. Third-Party Python Dependencies (`environment/requirements.lock`)
All runtime and test dependencies are standard permissive open-source packages (MIT / BSD-3-Clause / Apache-2.0 / PSF-2.0; unmodified `certifi` under MPL-2.0 as transitive CA bundle):

| Package | Version | SPDX License |
|---|---|---|
| `annotated-doc` | `0.0.7` | MIT |
| `annotated-types` | `0.8.0` | MIT |
| `anyio` | `4.16.0` | MIT |
| `certifi` | `2026.11.20` | MPL-2.0 (CA bundle) |
| `click` | `8.5.1` | BSD-3-Clause |
| `fastapi` | `0.168.5` | MIT |
| `h11` | `0.16.0` | MIT |
| `httpcore` | `1.0.9` | BSD-3-Clause |
| `httpx` | `0.29.0` | BSD-3-Clause |
| `idna` | `3.22` | BSD-3-Clause |
| `iniconfig` | `2.3.1` | MIT |
| `opentelemetry-api` | `1.46.2` | Apache-2.0 |
| `packaging` | `26.4` | Apache-2.0 OR BSD-2-Clause |
| `pluggy` | `1.7.0` | MIT |
| `pydantic` | `2.14.4` | MIT |
| `pydantic-core` | `2.50.5` | MIT |
| `pygments` | `2.21.1` | BSD-2-Clause |
| `pytest` | `9.2.0` | MIT |
| `pytest-asyncio` | `1.5.0` | Apache-2.0 |
| `starlette` | `1.11.2` | BSD-3-Clause |
| `typing-extensions` | `4.16.0` | PSF-2.0 |
| `typing-inspection` | `0.4.5` | MIT |
| `uvicorn` | `0.58.0` | BSD-3-Clause |

> Note: `certifi` (`MPL-2.0`) is a transitive dependency of `httpx`; it is unmodified and used solely as a standard CA bundle. All direct dependencies (`fastapi`, `uvicorn`, `pydantic`, `httpx`, `pytest`, `pytest-asyncio`) are MIT / BSD-3-Clause / Apache-2.0.
