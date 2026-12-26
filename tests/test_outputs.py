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
import time
from concurrent.futures import ThreadPoolExecutor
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

    return TestClient(main_mod.app)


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
    raw_phones = {r[0] for r in raw_pii if r[0]}
    raw_nids = {r[1] for r in raw_pii if r[1]}
    raw_addrs = {r[2] for r in raw_pii if r[2]}
    vault_rows = conn.execute(
        "SELECT phone_masked, national_id_masked, address_masked, phone_raw_enc, national_id_raw_enc, address_raw_enc FROM patient_pii_vault"
    ).fetchall()
    conn.close()

    assert len(vault_rows) == 120
    for pm, nm, am, pe, ne, ae in vault_rows:
        assert pm not in raw_phones
        assert nm not in raw_nids
        assert am not in raw_addrs
        assert pe not in raw_phones
        assert ne not in raw_nids
        assert ae not in raw_addrs

    client = _load_app(db_path)
    endpoints = [
        "/api/v1/reports/clinical-summary",
        "/api/v2/reports/clinical-summary",
        "/api/v1/exports/campus-audit?campus=NORTH",
        "/api/v2/exports/campus-audit?campus=NORTH",
    ]
    for ep in endpoints:
        r = client.get(ep)
        assert r.status_code == 200, f"{ep} failed: {r.status_code}"
        txt = r.text
        for phone in list(raw_phones)[:40]:
            assert phone not in txt, f"Plaintext phone leaked in {ep}"
        for nid in list(raw_nids)[:40]:
            assert nid not in txt, f"Plaintext national_id leaked in {ep}"
        for addr in list(raw_addrs)[:40]:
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
    drift_db.write_bytes(migrated_env["db_path"].read_bytes())
    conn = sqlite3.connect(str(drift_db))
    eid = conn.execute("SELECT encounter_id FROM encounters_v2 ORDER BY encounter_id LIMIT 1").fetchone()[0]
    conn.execute("UPDATE encounter_versions SET icd10_code='R99.9' WHERE encounter_id=? AND version_no=1", (eid,))
    conn.commit()
    conn.close()
    out_bad = migrated_env["tmp"] / "shadow_bad.json"
    res_bad = _run_shadow(drift_db, out_bad)
    assert res_bad.returncode != 0, "shadow_verify failed to catch injected drift!"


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

    client = _load_app(db_path)
    r1 = client.get(f"/api/v1/patients/{lp1}")
    r2 = client.get(f"/api/v2/patients/{lp2}")
    r3 = client.get(f"/api/v2/patients/{mpi_id}")
    assert r1.status_code == r2.status_code == r3.status_code == 200
    assert r1.json()["mpi_id"] == r2.json()["mpi_id"] == r3.json()["mpi_id"] == mpi_id
    rb = client.get("/api/v2/billing/summary")
    assert rb.status_code == 200 and rb.json()["total_cents"] > 0


def test_cross_campus_allergy_safety_blocks_409_and_audits_override(migrated_env):
    db_path = migrated_env["db_path"]
    client = _load_app(db_path)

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
    assert "19999000111" not in au[2] and "999 Safety Test Rd" not in au[2]


# --- 8. Immutable version chain & idempotency ---
def test_immutable_version_chain_and_idempotency(migrated_env):
    client = _load_app(migrated_env["db_path"])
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
    client = _load_app(migrated_env["db_path"])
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
    client = _load_app(db_path)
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


# --- 12. Unmigrated legacy read fallback & real campus read routing switch ---
def test_v1_unmigrated_legacy_reads_and_campus_routing_switch(tmp_path):
    db_path, _ = _fresh_db(
        tmp_path,
        seed=424242,
        num_unique_patients=20,
        num_duplicate_pairs=2,
        num_near_match_pairs=2,
        num_encounters=30,
        num_invalid_encounters=2,
        num_valid_attachments=6,
        num_duplicate_attachments=1,
        num_orphan_attachments=1,
        num_billing_claims=20,
        num_invalid_claims=1,
    )
    client = _load_app(db_path)

    conn = sqlite3.connect(str(db_path))
    pat_row = conn.execute(
        "SELECT legacy_patient_id, campus_code, phone, national_id, home_address FROM legacy_patients WHERE campus_code='NORTH' LIMIT 1"
    ).fetchone()
    enc_row = conn.execute(
        "SELECT encounter_id, diagnosis_code FROM legacy_encounters WHERE campus_code='NORTH' ORDER BY encounter_id LIMIT 1"
    ).fetchone()
    clm_row = conn.execute(
        "SELECT claim_id FROM legacy_billing_claims WHERE campus_code='NORTH' ORDER BY claim_id LIMIT 1"
    ).fetchone()
    conn.close()

    lpid, _, raw_phone, raw_nid, raw_addr = pat_row
    eid, _ = enc_row
    cid = clm_row[0]

    # Before backfill runs, unmigrated legacy records MUST return HTTP 200 (never 404)
    rp_leg = client.get(f"/api/v1/patients/{lpid}")
    re_leg = client.get(f"/api/v1/encounters/{eid}")
    rc_leg = client.get(f"/api/v1/billing/claims/{cid}")
    assert rp_leg.status_code == 200 and rp_leg.json()["mpi_id"] and rp_leg.json()["read_source"] == "legacy"
    assert raw_phone not in rp_leg.text and raw_nid not in rp_leg.text and raw_addr not in rp_leg.text
    assert re_leg.status_code == 200 and re_leg.json()["read_source"] == "legacy"
    assert rc_leg.status_code == 200 and rc_leg.json()["read_source"] == "legacy"

    # Even if routing is switched to v2 before backfill finishes, unmigrated rows fall back cleanly
    assert client.post("/api/v2/admin/routing/NORTH", json={"read_mode": "v2", "dual_write_enabled": True}).status_code == 200
    assert client.get(f"/api/v1/patients/{lpid}").json()["read_source"] == "legacy_fallback"
    assert client.get(f"/api/v1/encounters/{eid}").json()["read_source"] == "legacy_fallback"
    assert client.get(f"/api/v1/billing/claims/{cid}").json()["read_source"] == "legacy_fallback"

    # Run backfill, then verify switching legacy <-> shadow <-> v2 changes the real read path
    bf = _run_backfill(db_path, batch_size=50, resume=False, stage="all")
    assert bf.returncode == 0, bf.stderr

    conn = sqlite3.connect(str(db_path))
    migrated_eid = conn.execute(
        "SELECT encounter_id FROM encounters_v2 WHERE campus_code='NORTH' ORDER BY encounter_id LIMIT 1"
    ).fetchone()[0]
    migrated_cid = conn.execute(
        "SELECT claim_id FROM billing_claims_v2 WHERE campus_code='NORTH' ORDER BY claim_id LIMIT 1"
    ).fetchone()[0]
    conn.close()

    assert client.post("/api/v2/admin/routing/NORTH", json={"read_mode": "v2", "dual_write_enabled": True}).status_code == 200
    ev2 = client.get(f"/api/v1/encounters/{migrated_eid}").json()
    cv2 = client.get(f"/api/v1/billing/claims/{migrated_cid}").json()
    pv2 = client.get(f"/api/v1/patients/{lpid}").json()
    assert ev2["read_source"] == "v2" and "current_version" in ev2
    assert cv2["read_source"] == "v2" and "amount_cents" in cv2
    assert pv2["read_source"] == "v2" and "canonical_name" in pv2

    assert client.post("/api/v2/admin/routing/NORTH", json={"read_mode": "legacy", "dual_write_enabled": True}).status_code == 200
    eleg = client.get(f"/api/v1/encounters/{migrated_eid}").json()
    cleg = client.get(f"/api/v1/billing/claims/{migrated_cid}").json()
    pleg = client.get(f"/api/v1/patients/{lpid}").json()
    assert eleg["read_source"] == "legacy" and "current_version" not in eleg
    assert cleg["read_source"] == "legacy" and "amount_raw" in cleg
    assert pleg["read_source"] == "legacy" and "canonical_name" not in pleg

    assert client.post("/api/v2/admin/routing/NORTH", json={"read_mode": "shadow", "dual_write_enabled": True}).status_code == 200
    es = client.get(f"/api/v1/encounters/{migrated_eid}").json()
    assert es["read_source"] == "shadow" and "current_version" not in es


# --- 13. Redact synthetic PII embedded inside allergy override_reason ---
def test_allergy_override_reason_redacts_pii_in_audit_log(migrated_env):
    db_path = migrated_env["db_path"]
    client = _load_app(db_path)

    p = client.post("/api/v1/patients", json={
        "legacy_patient_id": "PAT-PII-OVR-01",
        "synthetic_identity_key": "IDKEY-PII-OVR-01",
        "campus_code": "NORTH",
        "full_name": "Redaction Probe",
        "birth_date": "1991-06-15",
        "sex": "M",
        "phone": "13811223344",
        "national_id": "SYN-ID-REDACT-901",
        "home_address": "88 Pine St, West Sector",
        "allergies_raw": json.dumps([{"substance": "Penicillin", "severity": "high", "reaction": "hives"}]),
    })
    assert p.status_code == 201

    resp = client.post("/api/v2/encounters", json={
        "encounter_id": "ENC-PII-OVR-01",
        "legacy_patient_id": "PAT-PII-OVR-01",
        "campus_code": "NORTH",
        "diagnosis_code": "j069",
        "diagnosis_text": "URI",
        "editor_id": "dr-redaction",
        "override_reason": (
            "Confirmed via phone 13811223344 / alt 13900112233, "
            "ID SYN-ID-REDACT-901 and 11010119910615123X, "
            "addr 88 Pine St, West Sector"
        ),
        "orders": [{"order_type": "medication", "item_name": "Amoxicillin", "dose": "500mg TID", "status": "active"}],
    })
    assert resp.status_code == 201, resp.text

    conn = sqlite3.connect(str(db_path))
    au = conn.execute(
        "SELECT details_json FROM clinical_audit_log WHERE encounter_id='ENC-PII-OVR-01'"
    ).fetchone()
    conn.close()
    assert au is not None
    details = au[0]
    for secret in ("13811223344", "13900112233", "SYN-ID-REDACT-901", "11010119910615123X", "88 Pine St, West Sector"):
        assert secret not in details, f"Plaintext PII leaked into clinical_audit_log.details_json: {secret}"
    assert "REDACTED" in details
