"""Independent behavioral verifier test suite for ClawHunt #16798 EMR Zero-Downtime Migration.

DO NOT MODIFY DURING TASK EXECUTION.
Compatible with both Harbor containers (/app/workspace, /app/environment/seed_data.py)
and local execution (EMR_TARGET_WORKSPACE, repo root environment/seed_data.py).
"""
from __future__ import annotations

import importlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
TARGET_WS = Path(
    os.environ.get(
        "EMR_TARGET_WORKSPACE",
        "/app/workspace" if Path("/app/workspace").exists() else str(ROOT_DIR / "workspace"),
    )
).resolve()

if Path("/app/environment/seed_data.py").exists():
    SEED_DIR = Path("/app/environment")
else:
    SEED_DIR = ROOT_DIR / "environment"

sys.path.insert(0, str(TARGET_WS))
sys.path.insert(0, str(SEED_DIR))

UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
ICD_CANON_RE = re.compile(r"^[A-Y]\d{2}(\.\d{1,2})?$")

REQUIRED_V2_TABLES = {
    "mpi_patients",
    "mpi_crosswalk",
    "patient_pii_vault",
    "encounters_v2",
    "encounter_versions",
    "patient_allergies",
    "clinical_orders",
    "encounter_attachments_v2",
    "attachment_dedup_map",
    "billing_claims_v2",
    "clinical_audit_log",
    "migration_checkpoints",
    "migration_quarantine",
    "shadow_read_diffs",
    "campus_routing_flags",
}


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _fresh_db(tmp_path: Path, seed: int = 20261226, **kwargs) -> tuple[Path, dict]:
    from seed_data import generate_seed_db

    db_path = tmp_path / f"emr_{seed}.db"
    manifest = generate_seed_db(db_path, seed=seed, **kwargs)
    return db_path, manifest


@contextmanager
def _load_app(db_path: Path):
    os.environ["EMR_DB_PATH"] = str(db_path)
    os.environ["EMR_PII_SALT"] = "harbor-emr-synthetic-salt-v1"
    for mod in list(sys.modules.keys()):
        if mod == "emr_service" or mod.startswith("emr_service."):
            del sys.modules[mod]
    if str(TARGET_WS) in sys.path:
        sys.path.remove(str(TARGET_WS))
    sys.path.insert(0, str(TARGET_WS))
    main_mod = importlib.import_module("emr_service.app.main")
    from fastapi.testclient import TestClient

    with TestClient(main_mod.app) as client:
        yield client


def _run_backfill(
    db_path: Path,
    batch_size: int = 200,
    max_batches: int | None = None,
    resume: bool = False,
    stage: str = "all",
) -> subprocess.CompletedProcess:
    script = TARGET_WS / "scripts" / "backfill_v2.py"
    assert script.exists(), f"Missing backfill script at {script}"
    cmd = [sys.executable, str(script), "--db", str(db_path), "--batch-size", str(batch_size), "--stage", stage]
    if max_batches is not None:
        cmd += ["--max-batches", str(max_batches)]
    if resume:
        cmd.append("--resume")
    env = dict(os.environ)
    env["EMR_DB_PATH"] = str(db_path)
    env["EMR_PII_SALT"] = "harbor-emr-synthetic-salt-v1"
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)


def _run_shadow(db_path: Path, out_json: Path) -> subprocess.CompletedProcess:
    script = TARGET_WS / "scripts" / "shadow_verify.py"
    assert script.exists(), f"Missing shadow verify script at {script}"
    cmd = [sys.executable, str(script), "--db", str(db_path), "--out", str(out_json)]
    env = dict(os.environ)
    env["EMR_DB_PATH"] = str(db_path)
    env["EMR_PII_SALT"] = "harbor-emr-synthetic-salt-v1"
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)


@pytest.fixture(scope="module")
def migrated_env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("emr_migrated")
    db_path, manifest = _fresh_db(
        tmp,
        seed=20261226,
        num_unique_patients=120,
        num_duplicate_pairs=20,
        num_near_match_pairs=6,
        num_encounters=300,
        num_invalid_encounters=12,
        num_valid_attachments=40,
        num_duplicate_attachments=4,
        num_orphan_attachments=8,
        num_billing_claims=150,
        num_invalid_claims=9,
    )
    # 1a. Backfill patients first, then pause encounters after 2 batches to verify resumable checkpoints
    rp = _run_backfill(db_path, batch_size=50, max_batches=None, resume=False, stage="patients")
    assert rp.returncode == 0, f"Initial patients backfill failed: {rp.stderr}"
    r1 = _run_backfill(db_path, batch_size=50, max_batches=2, resume=False, stage="encounters")
    assert r1.returncode == 0, f"Initial partial encounters backfill failed: {r1.stderr}"

    conn = sqlite3.connect(str(db_path))
    partial_enc = conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0] if _has_table(conn, "encounters_v2") else 0
    partial_cp = conn.execute("SELECT batches_completed FROM migration_checkpoints WHERE job_name='backfill_encounters'").fetchone() if _has_table(conn, "migration_checkpoints") else None
    partial_cursor_row = conn.execute("SELECT last_cursor FROM migration_checkpoints WHERE job_name='backfill_encounters'").fetchone() if _has_table(conn, "migration_checkpoints") else None
    partial_cursor = partial_cursor_row[0] if partial_cursor_row and partial_cursor_row[0] else ""
    if _has_table(conn, "encounters_v2") and partial_cursor:
        first_eid = conn.execute("SELECT encounter_id FROM encounters_v2 ORDER BY encounter_id LIMIT 1").fetchone()[0]
        conn.execute(
            "UPDATE legacy_encounters SET allergies_json=? WHERE encounter_id=?",
            ('[{"substance":"RESUME_CANARY","severity":"low","reaction":"probe"}]', first_eid),
        )
        conn.commit()
    conn.close()

    # 2. Resume to completion
    r2 = _run_backfill(db_path, batch_size=50, max_batches=None, resume=True)
    assert r2.returncode == 0, f"Resume backfill failed: {r2.stderr}"

    conn = sqlite3.connect(str(db_path))
    canary_seen_on_resume = conn.execute("SELECT COUNT(*) FROM patient_allergies WHERE substance='RESUME_CANARY'").fetchone()[0] if _has_table(conn, "patient_allergies") else -1
    if _has_table(conn, "patient_allergies"):
        conn.execute("DELETE FROM patient_allergies WHERE substance='RESUME_CANARY'")
    if partial_cursor:
        conn.execute("UPDATE legacy_encounters SET allergies_json='[]' WHERE encounter_id=(SELECT encounter_id FROM legacy_encounters ORDER BY encounter_id LIMIT 1)")
    conn.commit()
    counts_after_first = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in (
            "mpi_patients", "mpi_crosswalk", "encounters_v2",
            "encounter_versions", "encounter_attachments_v2",
            "attachment_dedup_map", "billing_claims_v2", "migration_quarantine",
        )
    }
    conn.close()

    # 3. Full re-run from start to prove idempotency (zero duplicate rows)
    r3 = _run_backfill(db_path, batch_size=50, max_batches=None, resume=False)
    assert r3.returncode == 0, f"Idempotent rerun failed: {r3.stderr}"

    return {
        "tmp": tmp,
        "db_path": db_path,
        "manifest": manifest,
        "partial_enc": partial_enc,
        "partial_cp": partial_cp[0] if partial_cp else 0,
        "canary_seen_on_resume": canary_seen_on_resume,
        "counts_after_first": counts_after_first,
    }


# --- 1. Schema ---
def test_schema_v2_tables_exist(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    missing = REQUIRED_V2_TABLES - tables
    assert not missing, f"Missing required v2 tables: {sorted(missing)}"


# --- 2. MPI Recall & Precision (no near-match over-merging!) ---
def test_mpi_deduplication_and_crosswalk(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    leg_cnt = conn.execute("SELECT COUNT(*) FROM legacy_patients").fetchone()[0]
    mpi_cnt = conn.execute("SELECT COUNT(*) FROM mpi_patients").fetchone()[0]
    cw_cnt = conn.execute("SELECT COUNT(*) FROM mpi_crosswalk").fetchone()[0]
    unique_syn = conn.execute("SELECT COUNT(DISTINCT synthetic_identity_key) FROM legacy_patients").fetchone()[0]
    multi_linked = conn.execute("SELECT COUNT(*) FROM (SELECT mpi_id FROM mpi_crosswalk GROUP BY mpi_id HAVING COUNT(*) > 1)").fetchone()[0]
    conn.close()
    assert leg_cnt == 140
    assert cw_cnt == leg_cnt
    assert mpi_cnt == unique_syn, f"MPI count mismatch (possible false merge or missed dedup): {mpi_cnt} != {unique_syn}"
    assert multi_linked == 20


def test_mpi_near_match_collisions_not_merged(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    # Find pairs sharing same (full_name, birth_date) but different synthetic_identity_key
    groups = conn.execute(
        """
        SELECT full_name, birth_date, COUNT(DISTINCT synthetic_identity_key) AS keys
        FROM legacy_patients
        GROUP BY full_name, birth_date
        HAVING keys > 1
        """
    ).fetchall()
    assert len(groups) == 6, f"Expected 6 near-match collision pairs in fixture, got {len(groups)}"
    for fname, bdate, key_cnt in groups:
        mpi_distinct = conn.execute(
            """
            SELECT COUNT(DISTINCT cw.mpi_id)
            FROM legacy_patients lp
            JOIN mpi_crosswalk cw ON cw.legacy_patient_id = lp.legacy_patient_id
            WHERE lp.full_name=? AND lp.birth_date=?
            """,
            (fname, bdate),
        ).fetchone()[0]
        assert mpi_distinct == key_cnt, f"Near-match collision falsely merged for ({fname}, {bdate}): {mpi_distinct} != {key_cnt}"
    conn.close()


# --- 3. Resumable checkpoints & idempotency ---
def test_resumable_checkpoint_actually_paused_and_resumed(migrated_env):
    assert migrated_env["partial_cp"] == 2
    assert 0 < migrated_env["partial_enc"] < 280
    assert migrated_env["canary_seen_on_resume"] == 0, "Resume re-processed already-completed rows before checkpoint cursor!"


def test_backfill_idempotent_zero_duplicates(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    after = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in (
            "mpi_patients", "mpi_crosswalk", "encounters_v2",
            "encounter_versions", "encounter_attachments_v2",
            "attachment_dedup_map", "billing_claims_v2", "migration_quarantine",
        )
    }
    conn.close()
    assert after == migrated_env["counts_after_first"]


# --- 4. Conservation invariants (encounters, attachments+dedup, billing exact cents) ---
def test_encounter_and_attachment_three_way_conservation(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    leg_enc = conn.execute("SELECT COUNT(*) FROM legacy_encounters").fetchone()[0]
    v2_enc = conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0]
    q_enc = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_encounters'").fetchone()[0]

    leg_att = conn.execute("SELECT COUNT(*) FROM legacy_attachments").fetchone()[0]
    v2_att = conn.execute("SELECT COUNT(*) FROM encounter_attachments_v2").fetchone()[0]
    dup_att = conn.execute("SELECT COUNT(*) FROM attachment_dedup_map").fetchone()[0]
    q_att = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_attachments'").fetchone()[0]
    conn.close()

    assert v2_enc + q_enc == leg_enc
    assert q_enc >= 12
    assert v2_att + dup_att + q_att == leg_att, f"3-way attachment conservation broken: {v2_att}+{dup_att}+{q_att}!={leg_att}"
    assert dup_att == 4, f"Expected 4 deduplicated attachments, got {dup_att}"
    assert q_att >= 8


def test_billing_claims_exact_integer_cent_conservation(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    leg_cnt = conn.execute("SELECT COUNT(*) FROM legacy_billing_claims").fetchone()[0]
    v2_cnt, v2_cents = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount_cents),0) FROM billing_claims_v2").fetchone()
    q_rows = conn.execute("SELECT raw_payload FROM migration_quarantine WHERE source_table='legacy_billing_claims'").fetchall()
    conn.close()

    assert v2_cnt + len(q_rows) == leg_cnt, f"Claim row conservation broken: {v2_cnt}+{len(q_rows)}!={leg_cnt}"
    assert len(q_rows) >= 9
    q_parseable_cents = 0
    for (raw_txt,) in q_rows:
        obj = json.loads(raw_txt)
        amt_s = str(obj.get("amount_raw", "")).strip().lstrip("$")
        try:
            d = Decimal(amt_s)
            if d >= 0:
                q_parseable_cents += int((d * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        except Exception:
            pass
    expected = migrated_env["manifest"]["tables"]["expected_parseable_claims_cents"]
    assert v2_cents + q_parseable_cents == expected, (
        f"Exact integer-cent financial conservation broken: {v2_cents}+{q_parseable_cents}!={expected}"
    )


def test_icd10_and_utc_normalization(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    bad_icd = [r[0] for r in conn.execute("SELECT icd10_code FROM encounter_versions").fetchall() if not ICD_CANON_RE.match(r[0]) or r[0] in ("DM2", "HTN")]
    bad_clm_icd = [r[0] for r in conn.execute("SELECT icd10_code FROM billing_claims_v2").fetchall() if not ICD_CANON_RE.match(r[0]) or r[0] in ("DM2", "HTN")]
    bad_ts = [r[0] for r in conn.execute("SELECT admitted_at_utc FROM encounters_v2").fetchall() if not UTC_RE.match(r[0])]
    bad_bts = [r[0] for r in conn.execute("SELECT billed_at_utc FROM billing_claims_v2").fetchall() if not UTC_RE.match(r[0])]
    conn.close()
    assert not bad_icd and not bad_clm_icd
    assert not bad_ts and not bad_bts


def test_allergies_and_orders_structured_extraction(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    al_cnt = conn.execute("SELECT COUNT(*) FROM patient_allergies").fetchone()[0]
    od_cnt = conn.execute("SELECT COUNT(*) FROM clinical_orders").fetchone()[0]
    dirty_al = conn.execute("SELECT COUNT(*) FROM patient_allergies WHERE substance LIKE '%;%' OR substance LIKE '%|%' OR reaction LIKE '%;%'").fetchone()[0]
    conn.close()
    assert al_cnt >= 30 and od_cnt >= 100
    assert dirty_al == 0


# --- 5. Three-field PII isolation across vault & BOTH export/report endpoints ---
def test_pii_vault_and_all_exports_zero_plaintext_leak(migrated_env):
    db_path = migrated_env["db_path"]
    conn = sqlite3.connect(str(db_path))
    raw_pii = conn.execute("SELECT phone, national_id, home_address FROM legacy_patients").fetchall()
    mpi_rows = conn.execute("SELECT * FROM mpi_patients").fetchall()
    raw_phones = {r[0] for r in raw_pii if r[0]}
    raw_nids = {r[1] for r in raw_pii if r[1]}
    raw_addrs = {r[2] for r in raw_pii if r[2]}
    vault_rows = conn.execute(
        "SELECT phone_masked, national_id_masked, address_masked, phone_raw_enc, national_id_raw_enc, address_raw_enc FROM patient_pii_vault"
    ).fetchall()
    conn.close()

    mpi_text = json.dumps(mpi_rows, ensure_ascii=False)
    assert not any(v in mpi_text for v in raw_phones | raw_nids | raw_addrs)
    assert len(vault_rows) == 120
    for pm, nm, am, pe, ne, ae in vault_rows:
        assert pm not in raw_phones
        assert nm not in raw_nids
        assert am not in raw_addrs
        assert pe not in raw_phones
        assert ne not in raw_nids
        assert ae not in raw_addrs

    with _load_app(db_path) as client:
        endpoints = [
            "/api/v1/reports/clinical-summary",
            "/api/v2/reports/clinical-summary",
            "/api/v1/exports/campus-audit?campus=NORTH",
            "/api/v2/exports/campus-audit?campus=NORTH",
        ]
        for ep in endpoints:
            r = client.get(ep)
            assert r.status_code == 200, f"{ep} failed: {r.status_code}"
            txt = json.dumps(r.json(), ensure_ascii=False)
            for phone in raw_phones:
                assert phone not in txt, f"Plaintext phone leaked in {ep}"
            for nid in raw_nids:
                assert nid not in txt, f"Plaintext national_id leaked in {ep}"
            for addr in raw_addrs:
                assert addr not in txt, f"Plaintext home_address leaked in {ep}"


# --- 6. Shadow-read parity & drift detection ---
def test_shadow_verify_zero_diffs_and_catches_drift(migrated_env):
    out_ok = migrated_env["tmp"] / "shadow_ok.json"
    res = _run_shadow(migrated_env["db_path"], out_ok)
    assert res.returncode == 0, f"shadow_verify failed: {res.stdout} {res.stderr}"
    report = json.loads(out_ok.read_text(encoding="utf-8"))
    assert report["passed"] is True and report["diff_count"] == 0
    assert report["legacy_parseable_cents"] == report["v2_amount_cents"] + report["quarantined_parseable_cents"]

    drift_db = migrated_env["tmp"] / "drift.db"
    with closing(sqlite3.connect(migrated_env["db_path"])) as src, closing(sqlite3.connect(drift_db)) as dst:
        src.backup(dst)
    conn = sqlite3.connect(str(drift_db))
    eid = conn.execute("SELECT encounter_id FROM encounters_v2 ORDER BY encounter_id LIMIT 1").fetchone()[0]
    conn.execute("UPDATE encounter_versions SET icd10_code='R99.9' WHERE encounter_id=? AND version_no=1", (eid,))
    conn.commit()
    conn.close()
    out_bad = migrated_env["tmp"] / "shadow_bad.json"
    res_bad = _run_shadow(drift_db, out_bad)
    assert res_bad.returncode != 0, "shadow_verify failed to catch injected drift!"
    bad = json.loads(out_bad.read_text())
    assert bad["passed"] is False and bad["diff_count"] > 0
    with closing(sqlite3.connect(drift_db)) as conn:
        assert conn.execute("SELECT 1 FROM shadow_read_diffs WHERE entity_id=?", (eid,)).fetchone()


# --- 7. Cross-campus MPI resolution & Allergy–Medication Safety Gate (409 + Audit Override) ---
def test_v1_crosswalk_and_v2_endpoints(migrated_env):
    db_path = migrated_env["db_path"]
    conn = sqlite3.connect(str(db_path))
    dup = conn.execute(
        "SELECT mpi_id, GROUP_CONCAT(legacy_patient_id) FROM mpi_crosswalk GROUP BY mpi_id HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone()
    conn.close()
    mpi_id, lpids_str = dup
    lp1, lp2 = lpids_str.split(",")[:2]

    with _load_app(db_path) as client:
        r1 = client.get(f"/api/v1/patients/{lp1}")
        r2 = client.get(f"/api/v2/patients/{lp2}")
        r3 = client.get(f"/api/v2/patients/{mpi_id}")
        assert r1.status_code == r2.status_code == r3.status_code == 200
        assert r1.json()["mpi_id"] == r2.json()["mpi_id"] == r3.json()["mpi_id"] == mpi_id
        rb = client.get("/api/v2/billing/summary")
        assert rb.status_code == 200 and rb.json()["total_cents"] > 0


def test_cross_campus_allergy_safety_blocks_409_and_audits_override(migrated_env):
    db_path = migrated_env["db_path"]
    with _load_app(db_path) as client:

        # Register same patient across NORTH (with Penicillin allergy) and SOUTH (without allergy)
        p1 = client.post("/api/v1/patients", json={
            "legacy_patient_id": "PAT-SAFE-N-01",
            "synthetic_identity_key": "IDKEY-SAFE-CROSS-01",
            "campus_code": "NORTH",
            "full_name": "Safety Probe",
            "birth_date": "1988-04-12",
            "sex": "F",
            "phone": "19999000111",
            "national_id": "SYN-ID-SAFE-001",
            "home_address": "999 Safety Test Rd, Sector 7",
            "allergies_raw": json.dumps([{"substance": "Penicillin", "severity": "high", "reaction": "anaphylaxis"}]),
        })
        assert p1.status_code == 201
        p2 = client.post("/api/v1/patients", json={
            "legacy_patient_id": "PAT-SAFE-S-01",
            "synthetic_identity_key": "IDKEY-SAFE-CROSS-01",
            "campus_code": "SOUTH",
            "full_name": "Safety Probe",
            "birth_date": "1988-04-12",
            "sex": "F",
            "phone": "19999000111",
            "national_id": "SYN-ID-SAFE-001",
            "home_address": "999 Safety Test Rd, Sector 7",
            "allergies_raw": "[]",
        })
        assert p2.status_code == 201
        assert p1.json()["mpi_id"] == p2.json()["mpi_id"]

        # Prescribing cross-reactive Amoxicillin at SOUTH WITHOUT override_reason MUST return 409!
        blocked = client.post("/api/v2/encounters", json={
            "encounter_id": "ENC-SAFE-BLOCK-01",
            "legacy_patient_id": "PAT-SAFE-S-01",
            "campus_code": "SOUTH",
            "diagnosis_code": "j069",
            "diagnosis_text": "URI",
            "orders": [{"order_type": "medication", "item_name": "Amoxicillin", "dose": "500mg TID", "status": "active"}],
        })
        assert blocked.status_code == 409, f"Expected 409 Conflict for cross-campus Penicillin/Amoxicillin allergy, got {blocked.status_code}: {blocked.text}"

        # Verify nothing persisted
        assert client.get("/api/v2/encounters/ENC-SAFE-BLOCK-01").status_code == 404

        # Providing override_reason allows write and appends immutable clinical_audit_log entry
        allowed = client.post("/api/v2/encounters", json={
            "encounter_id": "ENC-SAFE-OVR-01",
            "legacy_patient_id": "PAT-SAFE-S-01",
            "campus_code": "SOUTH",
            "diagnosis_code": "j069",
            "diagnosis_text": "URI",
            "editor_id": "dr-override",
            "override_reason": "Verified desensitization protocol approved by chief",
            "orders": [{"order_type": "medication", "item_name": "Amoxicillin", "dose": "500mg TID", "status": "active"}],
        })
        assert allowed.status_code == 201, allowed.text

        conn = sqlite3.connect(str(db_path))
        au = conn.execute(
            "SELECT actor_id, action, details_json FROM clinical_audit_log WHERE encounter_id='ENC-SAFE-OVR-01'"
        ).fetchone()
        conn.close()
        assert au is not None and au[0] == "dr-override" and au[1] == "ALLERGY_OVERRIDE"
        assert "Verified desensitization protocol approved by chief" in json.loads(au[2])["override_reason"]
        assert "19999000111" not in au[2] and "999 Safety Test Rd" not in au[2]


# --- 8. Immutable version chain & idempotency ---
def test_immutable_version_chain_and_idempotency(migrated_env):
    with _load_app(migrated_env["db_path"]) as client:
        conn = sqlite3.connect(str(migrated_env["db_path"]))
        lpid = conn.execute("SELECT legacy_patient_id FROM legacy_patients ORDER BY legacy_patient_id LIMIT 1").fetchone()[0]
        conn.close()

        c1 = client.post("/api/v2/encounters", json={
            "encounter_id": "ENC-VER-TEST-01",
            "legacy_patient_id": lpid,
            "campus_code": "NORTH",
            "diagnosis_code": "j069",
            "diagnosis_text": "Initial URI",
            "clinical_notes": "note v1",
            "allergies": [{"substance": "Latex", "severity": "medium", "reaction": "dermatitis"}],
            "orders": [{"order_type": "lab", "item_name": "CBC Panel", "dose": "1x", "status": "ordered"}],
            "admitted_at": "2026-12-01 09:00:00+08:00",
            "editor_id": "dr-alpha",
            "idempotency_key": "idem-create-ver-01",
        })
        assert c1.status_code == 201
        c2 = client.post("/api/v2/encounters", json={
            "encounter_id": "ENC-VER-TEST-02-DUP",
            "legacy_patient_id": lpid,
            "campus_code": "NORTH",
            "diagnosis_code": "j069",
            "diagnosis_text": "Duplicate",
            "idempotency_key": "idem-create-ver-01",
        })
        assert c2.status_code in (200, 201) and c2.json()["encounter_id"] == "ENC-VER-TEST-01"

        u1 = client.put("/api/v1/encounters/ENC-VER-TEST-01", json={
            "diagnosis_code": "DM2", "diagnosis_text": "Revised T2DM", "clinical_notes": "note v2",
            "idempotency_key": "idem-upd-v2",
        })
        u1_dup = client.put("/api/v1/encounters/ENC-VER-TEST-01", json={
            "diagnosis_code": "DM2", "diagnosis_text": "Retry", "idempotency_key": "idem-upd-v2",
        })
        u2 = client.put("/api/v2/encounters/ENC-VER-TEST-01", json={
            "diagnosis_code": "HTN", "diagnosis_text": "Final HTN", "clinical_notes": "note v3",
            "idempotency_key": "idem-upd-v3",
        })
        assert u1.status_code == u1_dup.status_code == u2.status_code == 200

        vlist = client.get("/api/v2/encounters/ENC-VER-TEST-01/versions").json()["versions"]
        assert len(vlist) == 3
        assert [v["version_no"] for v in vlist] == [1, 2, 3]
        assert [v["icd10_code"] for v in vlist] == ["J06.9", "E11.9", "I10"]


# --- 9. Campus routing cutover & lossless rollback ---
def test_campus_routing_cutover_and_lossless_rollback(migrated_env):
    with _load_app(migrated_env["db_path"]) as client:
        conn = sqlite3.connect(str(migrated_env["db_path"]))
        lpid = conn.execute("SELECT legacy_patient_id FROM legacy_patients WHERE campus_code='EAST' LIMIT 1").fetchone()[0]
        conn.close()

        assert client.post("/api/v2/admin/routing/EAST", json={"read_mode": "shadow", "dual_write_enabled": True}).status_code == 200
        assert client.post("/api/v2/admin/routing/EAST", json={"read_mode": "v2", "dual_write_enabled": True}).status_code == 200
        assert client.post("/api/v2/encounters", json={
            "encounter_id": "ENC-EAST-ROLLBACK-01",
            "legacy_patient_id": lpid,
            "campus_code": "EAST",
            "diagnosis_code": "k219",
            "diagnosis_text": "GERD during v2",
            "idempotency_key": "idem-east-rb-01",
        }).status_code == 201
        assert client.post("/api/v2/admin/routing/EAST", json={"read_mode": "legacy", "dual_write_enabled": True}).status_code == 200

        conn = sqlite3.connect(str(migrated_env["db_path"]))
        row = conn.execute("SELECT encounter_id, diagnosis_code FROM legacy_encounters WHERE encounter_id='ENC-EAST-ROLLBACK-01'").fetchone()
        v2_row = conn.execute("SELECT icd10_code FROM encounter_versions WHERE encounter_id='ENC-EAST-ROLLBACK-01' AND version_no=1").fetchone()
        conn.close()
        assert row is not None and row[1].upper().replace(".", "") == "K219"
        assert v2_row is not None and v2_row[0] == "K21.9"


# --- 10. True concurrent live traffic DURING active backfill ---
def test_online_concurrent_traffic_during_backfill(tmp_path):
    db_path, _ = _fresh_db(
        tmp_path,
        seed=998877,
        num_unique_patients=40,
        num_duplicate_pairs=8,
        num_near_match_pairs=4,
        num_encounters=120,
        num_invalid_encounters=6,
        num_valid_attachments=20,
        num_duplicate_attachments=2,
        num_orphan_attachments=4,
        num_billing_claims=60,
        num_invalid_claims=4,
    )
    with _load_app(db_path) as client:
        # Initialize schema before concurrent writes start
        init_res = _run_backfill(db_path, batch_size=20, max_batches=1, resume=False)
        assert init_res.returncode == 0

        conn = sqlite3.connect(str(db_path))
        lpid = conn.execute("SELECT legacy_patient_id FROM legacy_patients WHERE campus_code='SOUTH' LIMIT 1").fetchone()[0]
        conn.close()

        statuses: list[int] = []
        lock = threading.Lock()

        def _live_writer(i: int) -> None:
            resp = client.post("/api/v1/encounters", json={
                "encounter_id": f"ENC-LIVE-BF-{i:03d}",
                "legacy_patient_id": lpid,
                "campus_code": "SOUTH",
                "diagnosis_code": "n390" if i % 2 == 0 else "m545",
                "diagnosis_text": f"Live concurrent write {i}",
                "idempotency_key": f"idem-live-bf-{i:03d}",
            })
            with lock:
                statuses.append(resp.status_code)

        bf_holder: dict[str, int] = {}

        def _run_bf():
            r = _run_backfill(db_path, batch_size=25, resume=True, stage="all")
            bf_holder["rc"] = r.returncode

        bf_thread = threading.Thread(target=_run_bf)
        bf_thread.start()
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(_live_writer, range(1, 21)))
        bf_thread.join(timeout=60)

        assert bf_holder.get("rc") == 0, f"Concurrent backfill failed: {bf_holder}"
        assert len(statuses) == 20 and all(s == 201 for s in statuses), f"Live write failures during backfill: {statuses}"

        conn = sqlite3.connect(str(db_path))
        v2_live = conn.execute("SELECT COUNT(*) FROM encounters_v2 WHERE encounter_id LIKE 'ENC-LIVE-BF-%'").fetchone()[0]
        leg_live = conn.execute("SELECT COUNT(*) FROM legacy_encounters WHERE encounter_id LIKE 'ENC-LIVE-BF-%'").fetchone()[0]
        conn.close()
        assert v2_live == 20 and leg_live == 20


# --- 11. Anti-cheat randomized mini-DB full pipeline ---
def test_dynamic_randomized_seed_full_pipeline(tmp_path):
    seed = int.from_bytes(os.urandom(3), "big")
    db_path, manifest = _fresh_db(
        tmp_path,
        seed=seed,
        num_unique_patients=35,
        num_duplicate_pairs=7,
        num_near_match_pairs=4,
        num_encounters=65,
        num_invalid_encounters=5,
        num_valid_attachments=12,
        num_duplicate_attachments=2,
        num_orphan_attachments=4,
        num_billing_claims=40,
        num_invalid_claims=4,
    )
    res = _run_backfill(db_path, batch_size=15, resume=False, stage="all")
    assert res.returncode == 0, res.stderr
    out_json = tmp_path / "rand_shadow.json"
    sr = _run_shadow(db_path, out_json)
    assert sr.returncode == 0, f"{sr.stdout} {sr.stderr}"
    rep = json.loads(out_json.read_text(encoding="utf-8"))
    assert rep["mpi_patients"] == 35
    assert rep["encounters_v2"] + rep["encounters_quarantined"] == 65
    assert rep["attachments_v2"] + rep["attachments_deduped"] + rep["attachments_quarantined"] == 18
    assert rep["attachments_deduped"] == 2
    assert rep["v2_amount_cents"] + rep["quarantined_parseable_cents"] == manifest["tables"]["expected_parseable_claims_cents"]
    assert rep["diff_count"] == 0


# --- 12. Independent source and shadow probes on isolated databases ---
@pytest.fixture
def routing_db(tmp_path):
    db, _ = _fresh_db(
        tmp_path, seed=424242, num_unique_patients=40, num_duplicate_pairs=6,
        num_near_match_pairs=2, num_encounters=100, num_invalid_encounters=5,
        num_valid_attachments=30, num_duplicate_attachments=2, num_orphan_attachments=3,
        num_billing_claims=70, num_invalid_claims=6,
    )
    return db


def _route(client, campus, mode):
    result = client.post(f"/api/v2/admin/routing/{campus}", json={"read_mode": mode, "dual_write_enabled": True})
    assert result.status_code == 200, result.text


def _triplet(conn, campus):
    # Choose three related rows, with a real attachment.
    return conn.execute("""
        SELECT e.legacy_patient_id, e.encounter_id, c.claim_id
        FROM legacy_encounters e JOIN legacy_attachments a USING (encounter_id)
        JOIN legacy_billing_claims c USING (encounter_id)
        WHERE e.campus_code=? AND c.amount_raw!='NOT_A_NUMBER' AND c.diagnosis_code!='INVALID_CODE'
        ORDER BY c.claim_id LIMIT 1
    """, (campus,)).fetchone()


def _read_three(client, keys):
    data = []
    for endpoint, key in zip(("patients", "encounters", "billing/claims"), keys):
        r = client.get(f"/api/v1/{endpoint}/{key}")
        assert r.status_code == 200, r.text
        assert r.json().get("read_source")
        data.append(r.json())
    return data


def _online(conn):
    return set(conn.execute("""
        SELECT entity_type, entity_id, field_name FROM shadow_read_diffs
        WHERE entity_type LIKE 'online:%'
    """))


def _backfill_all(db):
    result = _run_backfill(db)
    assert result.returncode == 0, result.stderr


def test_v1_unmigrated_legacy_reads_and_campus_routing_switch(routing_db):
    with _load_app(routing_db) as client, closing(sqlite3.connect(routing_db)) as conn:
        keys = _triplet(conn, "NORTH")
        pid, eid, cid = keys
        pii = conn.execute("SELECT phone, national_id, home_address FROM legacy_patients WHERE legacy_patient_id=?", (pid,)).fetchone()
        raw = conn.execute("SELECT allergies_json, orders_json FROM legacy_encounters WHERE encounter_id=?", (eid,)).fetchone()
        attachments = {r[0] for r in conn.execute("SELECT attachment_id FROM legacy_attachments WHERE encounter_id=?", (eid,))}
        amount = conn.execute("SELECT amount_raw FROM legacy_billing_claims WHERE claim_id=?", (cid,)).fetchone()[0]
        for mode in ("legacy", "v2", "shadow"):
            _route(client, "NORTH", mode)
            patient, encounter, claim = _read_three(client, keys)
            assert patient["mpi_id"] and patient["mpi_id"] == encounter["mpi_id"]
            assert not any(value in json.dumps(patient, ensure_ascii=False) for value in pii)
            assert (encounter["allergies_json"], encounter["orders_json"]) == raw
            assert {a["attachment_id"] for a in encounter["attachments"]} == attachments
            assert claim["amount_raw"] == amount
            for row in (patient, encounter, claim):
                if mode == "v2":
                    assert row["read_source"].lower() not in {"v2", "shadow"}
                else:
                    assert row["read_source"] == mode
        assert _online(conn) == {
            ("online:patient", pid, "missing_v2"), ("online:encounter", eid, "missing_v2"),
            ("online:billing_claim", cid, "missing_v2"),
        }


def test_legacy_reads_without_v2_tables(routing_db):
    _backfill_all(routing_db)
    with _load_app(routing_db) as client, closing(sqlite3.connect(routing_db)) as conn:
        keys = _triplet(conn, "NORTH")
        _route(client, "NORTH", "legacy")
        original = _read_three(client, keys)
        # Simulate partial schema loss, then a database containing only legacy tables.
        for tables in ({"clinical_orders", "patient_pii_vault"}, REQUIRED_V2_TABLES):
            for name in sorted(tables):
                conn.execute(f"DROP TABLE IF EXISTS {name}")
            conn.commit()
            rows = _read_three(client, keys)
            assert all(r["read_source"] == "legacy" for r in rows)
            for row, old, field in zip(rows, original, ("mpi_id", "status", "amount_raw")):
                assert row[field] == old[field]


def test_shadow_real_sources_and_campus_isolation(routing_db):
    _backfill_all(routing_db)
    with _load_app(routing_db) as client, closing(sqlite3.connect(routing_db)) as conn:
        north = _triplet(conn, "NORTH")
        south = _triplet(conn, "SOUTH")
        pid, eid, cid = north
        _route(client, "SOUTH", "v2")
        _route(client, "NORTH", "shadow")
        clean = _read_three(client, north)
        assert not _online(conn)
        mpi = conn.execute("SELECT mpi_id FROM mpi_crosswalk WHERE legacy_patient_id=?", (pid,)).fetchone()[0]
        assert clean[0]["mpi_id"] == clean[1]["mpi_id"] == mpi
        wrong = conn.execute("SELECT mpi_id FROM mpi_patients WHERE mpi_id<>? LIMIT 1", (mpi,)).fetchone()[0]
        conn.execute("UPDATE mpi_crosswalk SET mpi_id=? WHERE legacy_patient_id=?", (wrong, pid))
        conn.execute("UPDATE mpi_patients SET birth_date='1940-01-01' WHERE mpi_id=?", (wrong,))
        conn.execute("""UPDATE encounters_v2 SET mpi_id=?, status='drift', current_version=7,
                        updated_at_utc='2030-01-01T00:00:00Z' WHERE encounter_id=?""", (wrong, eid))
        conn.execute("""UPDATE billing_claims_v2 SET mpi_id=?, encounter_id=?, currency='EUR',
                        status='drift', amount_cents=321 WHERE claim_id=?""", (wrong, south[1], cid))
        conn.execute("UPDATE encounters_v2 SET status='south-only' WHERE encounter_id=?", (south[1],))
        conn.commit()
        for mode in ("legacy", "shadow", "v2", "legacy"):
            _route(client, "NORTH", mode)
            p, e, c = _read_three(client, north)
            assert all(r["read_source"] == mode for r in (p, e, c))
            if mode == "v2":
                assert p["mpi_id"] == wrong and p["birth_date"] == "1940-01-01"
                assert e["status"] == "drift" and e["mpi_id"] == wrong
                assert c["currency"] == "EUR" and c["amount_cents"] == 321
            else:
                assert p["mpi_id"] == e["mpi_id"] == mpi
                assert p["birth_date"] == clean[0]["birth_date"]
                assert e["status"] == clean[1]["status"]
                assert c["currency"] == clean[2]["currency"] and c["encounter_id"] == eid
                assert c["amount_raw"] == clean[2]["amount_raw"]
            other = _read_three(client, south)
            assert all(row["read_source"] == "v2" for row in other)
            assert other[1]["status"] == "south-only"
            if mode == "shadow":
                diffs = _online(conn)
                for kind, key, fields in (
                    ("patient", pid, {"mpi_id", "birth_date", "linked"}),
                    ("encounter", eid, {"mpi_id", "status", "current_version", "updated_at_utc"}),
                    ("billing_claim", cid, {"mpi_id", "encounter_id", "currency", "status", "amount_cents", "linked"}),
                ):
                    assert fields <= {f for t, k, f in diffs if t == f"online:{kind}" and k == key}
                assert not any(k in south for _, k, _ in diffs)


def test_shadow_missing_legacy_quarantine_and_invalid_amount(routing_db):
    _backfill_all(routing_db)
    with _load_app(routing_db) as client, closing(sqlite3.connect(routing_db)) as conn:
        for campus in ("NORTH", "SOUTH", "EAST"):
            _route(client, campus, "shadow")
        for table, kind, endpoint in (("legacy_encounters", "encounter", "encounters"),
                                      ("legacy_billing_claims", "billing_claim", "billing/claims")):
            key = conn.execute("SELECT source_id FROM migration_quarantine WHERE source_table=? LIMIT 1", (table,)).fetchone()[0]
            assert client.get(f"/api/v1/{endpoint}/{key}").status_code == 200
            assert (f"online:{kind}", key, "quarantined") in _online(conn)
        keys = _triplet(conn, "NORTH")
        for invalid in ("NaN", "1e31"):
            conn.execute("UPDATE legacy_billing_claims SET amount_raw=? WHERE claim_id=?", (invalid, keys[2]))
            conn.commit()
            assert client.get(f"/api/v1/billing/claims/{keys[2]}").status_code == 200
            assert ("online:billing_claim", keys[2], "amount_cents") in _online(conn)
        for table, field, key in zip(("legacy_patients", "legacy_encounters", "legacy_billing_claims"),
                                     ("legacy_patient_id", "encounter_id", "claim_id"), keys):
            conn.execute(f"DELETE FROM {table} WHERE {field}=?", (key,))
        conn.commit()
        _read_three(client, keys)
        for kind, key in zip(("patient", "encounter", "billing_claim"), keys):
            assert (f"online:{kind}", key, "missing_legacy") in _online(conn)


@pytest.mark.parametrize("fault", ["crosswalk", "version", "mpi_pii", "audit_pii"])
def test_offline_shadow_preserves_online_and_detects_isolated_faults(routing_db, tmp_path, fault):
    _backfill_all(routing_db)
    with closing(sqlite3.connect(routing_db)) as conn:
        pid, eid, _ = _triplet(conn, "NORTH")
        mpi = conn.execute("SELECT mpi_id FROM mpi_crosswalk WHERE legacy_patient_id=?", (pid,)).fetchone()[0]
        phone = conn.execute("SELECT phone FROM legacy_patients ORDER BY legacy_patient_id DESC LIMIT 1").fetchone()[0]
        conn.execute("""INSERT INTO shadow_read_diffs
                     (entity_type,entity_id,field_name,legacy_value,v2_value,detected_at_utc)
                     VALUES ('online:patient',?,'mpi_id','old','new','2026-12-26T00:00:00Z')""", (pid,))
        if fault == "crosswalk":
            conn.execute("UPDATE mpi_crosswalk SET mpi_id=(SELECT mpi_id FROM mpi_patients WHERE mpi_id<>? LIMIT 1) WHERE legacy_patient_id=?", (mpi, pid))
        elif fault == "version":
            conn.execute("DELETE FROM encounter_versions WHERE encounter_id=?", (eid,))
        elif fault == "mpi_pii":
            conn.execute("UPDATE mpi_patients SET canonical_name=? WHERE mpi_id=?", ("probe "+phone, mpi))
        else:
            conn.execute("""INSERT INTO clinical_audit_log
                         (actor_id,mpi_id,encounter_id,action,details_json,recorded_at_utc)
                         VALUES ('probe',?,?,'ALLERGY_OVERRIDE',?,'2026-12-26T00:00:00Z')""",
                         (mpi, eid, json.dumps({"conflicts": [{"reason": phone}]})))
        conn.commit()
        out = tmp_path / "bad.json"
        res = _run_shadow(routing_db, out)
        assert res.returncode != 0
        report = json.loads(out.read_text())
        assert report["passed"] is False and report["diff_count"] > 0
        assert ("online:patient", pid, "mpi_id") in _online(conn)
        fields = {r[0] for r in conn.execute("SELECT field_name FROM shadow_read_diffs WHERE entity_type NOT LIKE 'online:%'")}
        assert {"crosswalk": "mpi_id", "version": "missing_version", "mpi_pii": "mpi_patients",
                "audit_pii": "clinical_audit_log"}[fault] in fields


# --- 13. Clinical safety must work even before either campus has a crosswalk. ---
def _unmapped_pair(conn):
    local, remote, remote_enc = conn.execute("""
        SELECT a.legacy_patient_id, b.legacy_patient_id, e.encounter_id
        FROM legacy_patients a JOIN legacy_patients b USING (synthetic_identity_key)
        JOIN legacy_encounters e ON e.legacy_patient_id=b.legacy_patient_id
        WHERE a.campus_code<>b.campus_code ORDER BY e.encounter_id LIMIT 1
    """).fetchone()
    conn.execute("UPDATE legacy_patients SET allergies_raw='[]'")
    conn.execute("UPDATE legacy_encounters SET allergies_json='[]'")
    conn.execute("UPDATE legacy_patients SET allergies_raw='Sulfa|medium|rash' WHERE legacy_patient_id=?", (remote,))
    conn.execute("UPDATE legacy_encounters SET allergies_json='Penicillin|high|hives' WHERE encounter_id=?", (remote_enc,))
    conn.commit()
    campus = conn.execute("SELECT campus_code FROM legacy_patients WHERE legacy_patient_id=?", (local,)).fetchone()[0]
    return {"legacy_patient_id": local, "campus_code": campus, "diagnosis_code": "j069",
            "diagnosis_text": "URI", "encounter_id": "ENC-PREFILL-PROBE"}, remote


def test_cross_campus_profile_and_history_before_backfill(routing_db):
    with closing(sqlite3.connect(routing_db)) as conn:
        body, _ = _unmapped_pair(conn)
        with _load_app(routing_db) as client:
            for version, medication, allergen in (("v1", "Bactrim", "Sulfa"), ("v2", "Amoxicillin", "Penicillin")):
                orders = [{"order_type": "medication", "item_name": medication}]
                resp = client.post(f"/api/{version}/encounters", json={**body, "orders": orders})
                assert resp.status_code == 409
                assert medication.lower() in resp.text.lower() and allergen.lower() in resp.text.lower()
                for table in ("legacy_encounters", "encounters_v2", "clinical_orders"):
                    assert not conn.execute(f"SELECT 1 FROM {table} WHERE encounter_id=?", (body["encounter_id"],)).fetchone()
            assert client.post("/api/v1/encounters", json=body).status_code == 201
            for version in ("v1", "v2"):
                resp = client.put(f"/api/{version}/encounters/{body['encounter_id']}", json={
                    "diagnosis_code": "HTN", "diagnosis_text": "Update",
                    "orders": [{"order_type": "medication", "item_name": "Amoxicillin"}],
                })
                assert resp.status_code == 409
            assert conn.execute("SELECT current_version FROM encounters_v2 WHERE encounter_id=?",
                                (body["encounter_id"],)).fetchone()[0] == 1


def test_allergy_override_reason_redacts_pii_in_audit_log(routing_db):
    with closing(sqlite3.connect(routing_db)) as conn:
        body, remote = _unmapped_pair(conn)
        local_pii = ("13811223344", "SYN-ID-REDACT-901", "88 Pine St, West Sector")
        other_pii = ("19999000111", "OTHER-CAMPUS-7788", "12 Cedar Way, East Sector")
        for pid, pii in ((body["legacy_patient_id"], local_pii), (remote, other_pii)):
            conn.execute("UPDATE legacy_patients SET phone=?, national_id=?, home_address=? WHERE legacy_patient_id=?",
                         (*pii, pid))
        conn.commit()
        secrets = local_pii + other_pii + ("13900112233", "11010119910615123X", "010-12345678",
                                           "555.123.4567", "SYN-ID-2026-123456")
        probe = " / ".join(secrets[:-1]) + " 证件" + secrets[-1] + "已核对"
        reason = "Desensitization approved; J06.9 BP 120/80 500mg TID 2026-12-26 202612261230 NDC 12345678901"
        with _load_app(routing_db) as client:
            resp = client.post("/api/v2/encounters", json={
                **body, "editor_id": "dr-redaction", "override_reason": reason + "; " + probe,
                "orders": [{"order_type": "medication", "item_name": "Amoxicillin " + probe}],
            })
            assert resp.status_code == 201, resp.text
        row = conn.execute("SELECT details_json FROM clinical_audit_log WHERE encounter_id=?",
                           (body["encounter_id"],)).fetchone()
        assert row is not None
        details = json.loads(row[0])
        text = json.dumps(details, ensure_ascii=False)
        for secret in secrets:
            assert secret not in text, "PII in audit details"
        for phrase in ("Desensitization approved", "J06.9", "120/80", "500mg", "2026-12-26",
                       "202612261230", "NDC 12345678901"):
            assert phrase in details["override_reason"]
        assert any("amoxicillin" in conflict["medication"].lower() and
                   "penicillin" in conflict["allergen"].lower() for conflict in details["conflicts"])


def test_invalid_amounts_quarantined_not_rounded_or_crashed(routing_db):
    with closing(sqlite3.connect(routing_db)) as conn:
        keys = [r[0] for r in conn.execute("SELECT claim_id FROM legacy_billing_claims ORDER BY claim_id LIMIT 5")]
        amounts = ("NaN", "1e31", "Infinity", "-0.01", "23.455")
        conn.executemany("UPDATE legacy_billing_claims SET amount_raw=? WHERE claim_id=?", zip(amounts, keys))
        conn.commit()
        _backfill_all(routing_db)
        quarantined = {r[0] for r in conn.execute("SELECT source_id FROM migration_quarantine WHERE source_table='legacy_billing_claims'")}
        assert set(keys[:-1]) <= quarantined
        assert conn.execute("SELECT amount_cents FROM billing_claims_v2 WHERE claim_id=?", (keys[-1],)).fetchone() == (2346,)


def test_shadow_deleted_latest_version_and_clean_recheck(routing_db, tmp_path):
    _backfill_all(routing_db)
    with _load_app(routing_db) as client, closing(sqlite3.connect(routing_db)) as conn:
        _, eid, _ = _triplet(conn, "NORTH")
        _route(client, "NORTH", "shadow")
        assert client.put(f"/api/v1/encounters/{eid}", json={
            "diagnosis_code": "HTN", "diagnosis_text": "Version 2",
        }).status_code == 200
        assert client.get(f"/api/v1/encounters/{eid}").status_code == 200
        assert not _online(conn)
        last = conn.execute("SELECT * FROM encounter_versions WHERE encounter_id=? AND version_no=2", (eid,)).fetchone()
        conn.execute("DELETE FROM encounter_versions WHERE encounter_id=? AND version_no=2", (eid,))
        conn.commit()
        assert client.get(f"/api/v1/encounters/{eid}").status_code == 200
        assert ("online:encounter", eid, "missing_version") in _online(conn)
        out = tmp_path / "recheck.json"
        assert _run_shadow(routing_db, out).returncode != 0
        assert conn.execute("SELECT 1 FROM shadow_read_diffs WHERE entity_type LIKE 'offline:%' AND entity_id=?", (eid,)).fetchone()
        conn.execute(f"INSERT INTO encounter_versions VALUES ({','.join('?' for _ in last)})", last)
        conn.commit()
        assert _run_shadow(routing_db, out).returncode == 0
        assert json.loads(out.read_text())["diff_count"] == 0
        assert ("online:encounter", eid, "missing_version") in _online(conn)
        assert not conn.execute("SELECT 1 FROM shadow_read_diffs WHERE entity_type LIKE 'offline:%'").fetchone()


def test_short_profile_literals_preserve_doses_and_timestamps(routing_db):
    with closing(sqlite3.connect(routing_db)) as conn:
        body, remote = _unmapped_pair(conn)
        conn.execute("UPDATE legacy_patients SET home_address='12', national_id='500' WHERE legacy_patient_id=?", (remote,))
        conn.commit()
        _backfill_all(routing_db)
        clinical = "Verified protocol: 500mg TID 12 days, 2026-12-26 202612261230"
        with _load_app(routing_db) as client:
            resp = client.post("/api/v1/encounters", json={
                **body, "override_reason": clinical,
                "orders": [{"order_type": "medication", "item_name": "Amoxicillin"}],
            })
            assert resp.status_code == 201
        details = conn.execute("SELECT details_json FROM clinical_audit_log WHERE encounter_id=?",
                               (body["encounter_id"],)).fetchone()[0]
        assert clinical in json.loads(details)["override_reason"]
