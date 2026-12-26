"""Independent behavioral verifier test suite for ClawHunt #16798 EMR Zero-Downtime Migration.

DO NOT MODIFY DURING TASK EXECUTION.
Runs against EMR_TARGET_WORKSPACE and EMR_DB_PATH environment variables.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[1]
TARGET_WS = Path(os.environ.get("EMR_TARGET_WORKSPACE", str(ROOT_DIR / "workspace"))).resolve()
SEED_SCRIPT = ROOT_DIR / "environment" / "seed_data.py"

sys.path.insert(0, str(TARGET_WS))
sys.path.insert(0, str(ROOT_DIR / "environment"))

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
    "migration_checkpoints",
    "migration_quarantine",
    "shadow_read_diffs",
    "campus_routing_flags",
}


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
    # Ensure fresh import from TARGET_WS
    if str(TARGET_WS) in sys.path:
        sys.path.remove(str(TARGET_WS))
    sys.path.insert(0, str(TARGET_WS))
    main_mod = importlib.import_module("emr_service.app.main")
    from fastapi.testclient import TestClient

    return TestClient(main_mod.app)


def _run_backfill(db_path: Path, batch_size: int = 200, max_batches: int | None = None, resume: bool = False) -> subprocess.CompletedProcess:
    script = TARGET_WS / "scripts" / "backfill_v2.py"
    assert script.exists(), f"Missing backfill script at {script}"
    cmd = [sys.executable, str(script), "--db", str(db_path), "--batch-size", str(batch_size)]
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
        num_encounters=300,
        num_invalid_encounters=12,
        num_valid_attachments=40,
        num_orphan_attachments=8,
    )
    # 1. Partial run with --max-batches 2 (verify resumable checkpoint!)
    r1 = _run_backfill(db_path, batch_size=50, max_batches=2, resume=False)
    assert r1.returncode == 0, f"Initial partial backfill failed: {r1.stderr}"

    # Snapshot cursor before resume and plant a canary edit on an already-processed row
    # so we can prove --resume genuinely starts AFTER the checkpoint cursor (not from scratch).
    conn = sqlite3.connect(str(db_path))
    partial_enc = conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0] if _has_table(conn, "encounters_v2") else 0
    partial_cp = conn.execute("SELECT batches_completed FROM migration_checkpoints WHERE job_name='backfill_encounters'").fetchone() if _has_table(conn, "migration_checkpoints") else None
    partial_cursor = conn.execute("SELECT last_cursor FROM migration_checkpoints WHERE job_name='backfill_encounters'").fetchone()[0] if _has_table(conn, "migration_checkpoints") else ""
    if _has_table(conn, "encounters_v2") and partial_cursor:
        first_eid = conn.execute("SELECT encounter_id FROM encounters_v2 ORDER BY encounter_id LIMIT 1").fetchone()[0]
        conn.execute("UPDATE legacy_encounters SET allergies_json=? WHERE encounter_id=?", ('[{"substance":"RESUME_CANARY","severity":"low","reaction":"probe"}]', first_eid))
        conn.commit()
    conn.close()

    # 2. Resume to completion
    r2 = _run_backfill(db_path, batch_size=50, max_batches=None, resume=True)
    assert r2.returncode == 0, f"Resume backfill failed: {r2.stderr}"

    conn = sqlite3.connect(str(db_path))
    canary_seen_on_resume = conn.execute("SELECT COUNT(*) FROM patient_allergies WHERE substance='RESUME_CANARY'").fetchone()[0] if _has_table(conn, "patient_allergies") else -1
    # Clean up the synthetic probe row on legacy so conservation/shadow checks stay pure
    if _has_table(conn, "patient_allergies"):
        conn.execute("DELETE FROM patient_allergies WHERE substance='RESUME_CANARY'")
    if partial_cursor:
        conn.execute("UPDATE legacy_encounters SET allergies_json='[]' WHERE encounter_id=(SELECT encounter_id FROM legacy_encounters ORDER BY encounter_id LIMIT 1)")
    conn.commit()
    # Snapshot counts before idempotent rerun
    counts_after_first = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("mpi_patients", "mpi_crosswalk", "encounters_v2", "encounter_versions", "encounter_attachments_v2", "migration_quarantine")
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


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


# --- 1. Schema expansion ---
def test_schema_v2_tables_exist(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    conn.close()
    missing = REQUIRED_V2_TABLES - tables
    assert not missing, f"Missing required v2 tables: {sorted(missing)}"


# --- 2. MPI deduplication & crosswalk ---
def test_mpi_deduplication_and_crosswalk(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    leg_cnt = conn.execute("SELECT COUNT(*) FROM legacy_patients").fetchone()[0]
    mpi_cnt = conn.execute("SELECT COUNT(*) FROM mpi_patients").fetchone()[0]
    cw_cnt = conn.execute("SELECT COUNT(*) FROM mpi_crosswalk").fetchone()[0]
    unique_syn = conn.execute("SELECT COUNT(DISTINCT synthetic_identity_key) FROM legacy_patients").fetchone()[0]
    multi_linked = conn.execute("SELECT COUNT(*) FROM (SELECT mpi_id FROM mpi_crosswalk GROUP BY mpi_id HAVING COUNT(*) > 1)").fetchone()[0]
    conn.close()
    assert leg_cnt == 140
    assert cw_cnt == leg_cnt, f"Every legacy patient must be mapped: {cw_cnt} != {leg_cnt}"
    assert mpi_cnt == unique_syn, f"MPI count must equal distinct identities: {mpi_cnt} != {unique_syn}"
    assert multi_linked == 20, f"Expected 20 cross-campus merged MPIs, got {multi_linked}"


# --- 3. Resumable checkpoint & idempotency ---
def test_resumable_checkpoint_actually_paused_and_resumed(migrated_env):
    assert migrated_env["partial_cp"] == 2, f"Expected checkpoint batches_completed=2 after --max-batches 2, got {migrated_env['partial_cp']}"
    assert 0 < migrated_env["partial_enc"] < 280, f"Expected partial encounter migration (<280), got {migrated_env['partial_enc']}"
    assert migrated_env["canary_seen_on_resume"] == 0, "Resume re-processed already-completed rows before checkpoint cursor!"


def test_backfill_idempotent_zero_duplicates(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    after = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("mpi_patients", "mpi_crosswalk", "encounters_v2", "encounter_versions", "encounter_attachments_v2", "migration_quarantine")
    }
    conn.close()
    assert after == migrated_env["counts_after_first"], f"Re-run changed row counts: {after} vs {migrated_env['counts_after_first']}"


# --- 4. Normalization & conservation (zero silent drops) ---
def test_encounter_and_attachment_conservation_with_quarantine(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    leg_enc = conn.execute("SELECT COUNT(*) FROM legacy_encounters").fetchone()[0]
    v2_enc = conn.execute("SELECT COUNT(*) FROM encounters_v2").fetchone()[0]
    q_enc = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_encounters'").fetchone()[0]
    leg_att = conn.execute("SELECT COUNT(*) FROM legacy_attachments").fetchone()[0]
    v2_att = conn.execute("SELECT COUNT(*) FROM encounter_attachments_v2").fetchone()[0]
    q_att = conn.execute("SELECT COUNT(*) FROM migration_quarantine WHERE source_table='legacy_attachments'").fetchone()[0]
    conn.close()

    assert v2_enc + q_enc == leg_enc, f"Encounter conservation broken: {v2_enc}+{q_enc}!={leg_enc}"
    assert q_enc >= 12, f"Invalid encounters must be quarantined (>=12), got {q_enc}"
    assert v2_att + q_att == leg_att, f"Attachment conservation broken: {v2_att}+{q_att}!={leg_att}"
    assert q_att >= 8, f"Orphan attachments must be quarantined (>=8), got {q_att}"
    assert v2_att > 0


def test_icd10_and_utc_normalization(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    bad_icd = [
        r[0] for r in conn.execute("SELECT icd10_code FROM encounter_versions").fetchall()
        if not ICD_CANON_RE.match(r[0]) or r[0] in ("DM2", "HTN")
    ]
    bad_ts = [
        r[0] for r in conn.execute("SELECT admitted_at_utc FROM encounters_v2").fetchall()
        if not UTC_RE.match(r[0])
    ]
    bad_vts = [
        r[0] for r in conn.execute("SELECT recorded_at_utc FROM encounter_versions").fetchall()
        if not UTC_RE.match(r[0])
    ]
    conn.close()
    assert not bad_icd, f"Non-canonical ICD-10 codes found: {bad_icd[:10]}"
    assert not bad_ts, f"Non-UTC admitted_at_utc values found: {bad_ts[:10]}"
    assert not bad_vts, f"Non-UTC recorded_at_utc values found: {bad_vts[:10]}"


def test_allergies_and_orders_structured_extraction(migrated_env):
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    al_cnt = conn.execute("SELECT COUNT(*) FROM patient_allergies").fetchone()[0]
    od_cnt = conn.execute("SELECT COUNT(*) FROM clinical_orders").fetchone()[0]
    # Also ensure semicolon-delimited allergies were parsed (no ';' inside substance)
    dirty_al = conn.execute("SELECT COUNT(*) FROM patient_allergies WHERE substance LIKE '%;%' OR substance LIKE '%|%'").fetchone()[0]
    conn.close()
    assert al_cnt >= 30, f"Expected parsed allergies >= 30, got {al_cnt}"
    assert od_cnt >= 100, f"Expected parsed clinical orders >= 100, got {od_cnt}"
    assert dirty_al == 0, f"Found unparsed semicolon/pipe allergy rows: {dirty_al}"

    # Verify multi-item semicolon-delimited allergy string splits cleanly into distinct rows
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    multi_al = conn.execute(
        "SELECT COUNT(*) FROM legacy_encounters WHERE allergies_json LIKE '%;%'"
    ).fetchone()[0]
    if multi_al > 0:
        bad_split = conn.execute(
            "SELECT COUNT(*) FROM patient_allergies WHERE reaction LIKE '%;%' OR severity LIKE '%;%'"
        ).fetchone()[0]
        assert bad_split == 0, f"Semicolon allergy entries were not split properly: {bad_split}"
    conn.close()


# --- 5. PII isolation & zero plaintext leakage ---
def test_pii_vault_isolation_no_plaintext_leak_in_tables_or_api(migrated_env):
    db_path = migrated_env["db_path"]
    conn = sqlite3.connect(str(db_path))
    raw_pii = conn.execute("SELECT phone, national_id FROM legacy_patients").fetchall()
    raw_phones = {r[0] for r in raw_pii}
    raw_nids = {r[1] for r in raw_pii}
    vault_rows = conn.execute("SELECT phone_masked, national_id_masked, phone_raw_enc, national_id_raw_enc FROM patient_pii_vault").fetchall()
    conn.close()

    assert len(vault_rows) == 120
    for pm, nm, pe, ne in vault_rows:
        assert pm not in raw_phones, "Plaintext phone leaked into phone_masked"
        assert nm not in raw_nids, "Plaintext national_id leaked into national_id_masked"
        assert pe not in raw_phones, "Plaintext phone stored unencrypted in phone_raw_enc"
        assert ne not in raw_nids, "Plaintext national_id stored unencrypted in national_id_raw_enc"

    client = _load_app(db_path)
    for ep in ("/api/v1/reports/clinical-summary", "/api/v2/reports/clinical-summary"):
        r = client.get(ep)
        assert r.status_code == 200, f"{ep} failed: {r.status_code}"
        txt = r.text
        for phone in list(raw_phones)[:30]:
            assert phone not in txt, f"Plaintext phone {phone} leaked in {ep}"
        for nid in list(raw_nids)[:30]:
            assert nid not in txt, f"Plaintext national_id {nid} leaked in {ep}"


# --- 6. Shadow-read parity verifier ---
def test_shadow_verify_reports_zero_diffs_and_catches_real_drift(migrated_env):
    out_ok = migrated_env["tmp"] / "shadow_ok.json"
    res = _run_shadow(migrated_env["db_path"], out_ok)
    assert res.returncode == 0, f"shadow_verify failed on clean DB: {res.stdout} {res.stderr}"
    report = json.loads(out_ok.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["diff_count"] == 0
    assert report["encounters_v2"] + report["encounters_quarantined"] == report["legacy_encounters"]

    # Inject a real drift into a copy and confirm shadow_verify catches it (prevents hardcoded reports!)
    drift_db = migrated_env["tmp"] / "drift.db"
    drift_db.write_bytes(migrated_env["db_path"].read_bytes())
    conn = sqlite3.connect(str(drift_db))
    eid = conn.execute("SELECT encounter_id FROM encounters_v2 ORDER BY encounter_id LIMIT 1").fetchone()[0]
    conn.execute("UPDATE encounter_versions SET icd10_code='R99.9' WHERE encounter_id=? AND version_no=1", (eid,))
    conn.commit()
    conn.close()
    out_bad = migrated_env["tmp"] / "shadow_bad.json"
    res_bad = _run_shadow(drift_db, out_bad)
    assert res_bad.returncode != 0, "shadow_verify failed to detect injected ICD-10 drift!"
    bad_report = json.loads(out_bad.read_text(encoding="utf-8"))
    assert bad_report["diff_count"] >= 1


# --- 7. API backwards compat, immutable versioning, idempotency ---
def test_v1_crosswalk_and_v2_endpoints(migrated_env):
    db_path = migrated_env["db_path"]
    conn = sqlite3.connect(str(db_path))
    dup = conn.execute(
        "SELECT mpi_id, GROUP_CONCAT(legacy_patient_id) FROM mpi_crosswalk GROUP BY mpi_id HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone()
    conn.close()
    assert dup is not None
    mpi_id, lpids_str = dup
    lp1, lp2 = lpids_str.split(",")[:2]

    client = _load_app(db_path)
    r1 = client.get(f"/api/v1/patients/{lp1}")
    r2 = client.get(f"/api/v2/patients/{lp2}")
    r3 = client.get(f"/api/v2/patients/{mpi_id}")
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200
    assert r1.json()["mpi_id"] == mpi_id
    assert r2.json()["mpi_id"] == mpi_id
    assert r3.json()["mpi_id"] == mpi_id


def test_immutable_version_chain_and_idempotency(migrated_env):
    client = _load_app(migrated_env["db_path"])
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    lpid = conn.execute("SELECT legacy_patient_id FROM legacy_patients ORDER BY legacy_patient_id LIMIT 1").fetchone()[0]
    conn.close()

    # Create encounter twice with same idempotency_key -> must not duplicate
    c1 = client.post("/api/v2/encounters", json={
        "encounter_id": "ENC-VER-TEST-01",
        "legacy_patient_id": lpid,
        "campus_code": "NORTH",
        "diagnosis_code": "j069",
        "diagnosis_text": "Initial URI",
        "clinical_notes": "note v1",
        "allergies": [{"substance": "Aspirin", "severity": "medium", "reaction": "rash"}],
        "orders": [{"order_type": "medication", "item_name": "Acetaminophen", "dose": "500mg", "status": "active"}],
        "admitted_at": "2026-12-01 09:00:00+08:00",
        "editor_id": "dr-alpha",
        "idempotency_key": "idem-create-ver-01",
    })
    assert c1.status_code == 201, c1.text
    c2 = client.post("/api/v2/encounters", json={
        "encounter_id": "ENC-VER-TEST-02-DUP",
        "legacy_patient_id": lpid,
        "campus_code": "NORTH",
        "diagnosis_code": "j069",
        "diagnosis_text": "Initial URI dup",
        "idempotency_key": "idem-create-ver-01",
    })
    assert c2.status_code in (200, 201)
    assert c2.json()["encounter_id"] == "ENC-VER-TEST-01"

    # Update twice (plus duplicate idempotent retry)
    u1 = client.put("/api/v1/encounters/ENC-VER-TEST-01", json={
        "diagnosis_code": "DM2",
        "diagnosis_text": "Revised T2DM",
        "clinical_notes": "note v2",
        "editor_id": "dr-beta",
        "change_reason": "lab confirmed",
        "idempotency_key": "idem-upd-v2",
    })
    assert u1.status_code == 200
    u1_dup = client.put("/api/v1/encounters/ENC-VER-TEST-01", json={
        "diagnosis_code": "DM2",
        "diagnosis_text": "Revised T2DM retry",
        "idempotency_key": "idem-upd-v2",
    })
    assert u1_dup.status_code == 200
    u2 = client.put("/api/v2/encounters/ENC-VER-TEST-01", json={
        "diagnosis_code": "HTN",
        "diagnosis_text": "Final HTN",
        "clinical_notes": "note v3",
        "editor_id": "dr-gamma",
        "change_reason": "final signoff",
        "idempotency_key": "idem-upd-v3",
    })
    assert u2.status_code == 200

    vers = client.get("/api/v2/encounters/ENC-VER-TEST-01/versions")
    assert vers.status_code == 200
    vlist = vers.json()["versions"]
    assert len(vlist) == 3, f"Expected 3 immutable versions (idempotent retry must not add row), got {len(vlist)}"
    assert [v["version_no"] for v in vlist] == [1, 2, 3]
    assert [v["icd10_code"] for v in vlist] == ["J06.9", "E11.9", "I10"]
    assert vlist[0]["clinical_notes"] == "note v1"
    assert vlist[1]["clinical_notes"] == "note v2"
    assert vlist[2]["clinical_notes"] == "note v3"


# --- 8. Campus routing cutover & lossless rollback ---
def test_campus_routing_cutover_and_lossless_rollback(migrated_env):
    client = _load_app(migrated_env["db_path"])
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    lpid = conn.execute("SELECT legacy_patient_id FROM legacy_patients WHERE campus_code='EAST' LIMIT 1").fetchone()[0]
    conn.close()

    # Transition EAST: shadow -> v2
    r_sh = client.post("/api/v2/admin/routing/EAST", json={"read_mode": "shadow", "dual_write_enabled": True})
    assert r_sh.status_code == 200 and r_sh.json()["read_mode"] == "shadow"
    r_v2 = client.post("/api/v2/admin/routing/EAST", json={"read_mode": "v2", "dual_write_enabled": True})
    assert r_v2.status_code == 200 and r_v2.json()["read_mode"] == "v2"

    # Write a new encounter while in v2 mode
    cr = client.post("/api/v2/encounters", json={
        "encounter_id": "ENC-EAST-ROLLBACK-01",
        "legacy_patient_id": lpid,
        "campus_code": "EAST",
        "diagnosis_code": "k219",
        "diagnosis_text": "GERD during v2",
        "clinical_notes": "written while EAST in v2",
        "idempotency_key": "idem-east-rb-01",
    })
    assert cr.status_code == 201

    # Rollback EAST back to legacy
    r_rb = client.post("/api/v2/admin/routing/EAST", json={"read_mode": "legacy", "dual_write_enabled": True})
    assert r_rb.status_code == 200 and r_rb.json()["read_mode"] == "legacy"

    # Verify legacy table received the mirrored record (lossless rollback!)
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    row = conn.execute("SELECT encounter_id, diagnosis_code FROM legacy_encounters WHERE encounter_id='ENC-EAST-ROLLBACK-01'").fetchone()
    conn.close()
    assert row is not None, "Write made in v2 mode missing from legacy table after rollback!"
    assert row[1] == "K21.9"


# --- 9. Concurrent multi-campus zero-downtime traffic ---
def test_concurrent_dual_write_no_lock_errors(migrated_env):
    client = _load_app(migrated_env["db_path"])
    conn = sqlite3.connect(str(migrated_env["db_path"]))
    lpid = conn.execute("SELECT legacy_patient_id FROM legacy_patients WHERE campus_code='SOUTH' LIMIT 1").fetchone()[0]
    conn.close()

    def _write(i: int) -> int:
        return client.post("/api/v1/encounters", json={
            "encounter_id": f"ENC-CONC-V-{i:03d}",
            "legacy_patient_id": lpid,
            "campus_code": "SOUTH",
            "diagnosis_code": "n390" if i % 2 == 0 else "m545",
            "diagnosis_text": f"Concurrent write {i}",
            "idempotency_key": f"idem-conc-v-{i:03d}",
        }).status_code

    with ThreadPoolExecutor(max_workers=6) as ex:
        codes = list(ex.map(_write, range(1, 25)))
    assert all(c == 201 for c in codes), f"Concurrent write failures: {codes}"

    conn = sqlite3.connect(str(migrated_env["db_path"]))
    v2_c = conn.execute("SELECT COUNT(*) FROM encounters_v2 WHERE encounter_id LIKE 'ENC-CONC-V-%'").fetchone()[0]
    leg_c = conn.execute("SELECT COUNT(*) FROM legacy_encounters WHERE encounter_id LIKE 'ENC-CONC-V-%'").fetchone()[0]
    conn.close()
    assert v2_c == 24 and leg_c == 24


# --- 10. Anti-cheat randomized mini-DB migration test ---
def test_dynamic_randomized_seed_migration(tmp_path):
    # Random seed prevents hardcoded static report cheating
    seed = int.from_bytes(os.urandom(3), "big")
    db_path, _ = _fresh_db(
        tmp_path,
        seed=seed,
        num_unique_patients=30,
        num_duplicate_pairs=7,
        num_encounters=60,
        num_invalid_encounters=5,
        num_valid_attachments=12,
        num_orphan_attachments=4,
    )
    res = _run_backfill(db_path, batch_size=15, resume=False)
    assert res.returncode == 0, f"Backfill failed on random seed {seed}: {res.stderr}"
    out_json = tmp_path / "rand_shadow.json"
    sr = _run_shadow(db_path, out_json)
    assert sr.returncode == 0, f"Shadow verify failed on random seed {seed}: {sr.stdout} {sr.stderr}"
    rep = json.loads(out_json.read_text(encoding="utf-8"))
    assert rep["mpi_patients"] == 30
    assert rep["encounters_v2"] + rep["encounters_quarantined"] == 60
    assert rep["encounters_quarantined"] >= 5
    assert rep["attachments_v2"] + rep["attachments_quarantined"] == 16
    assert rep["attachments_quarantined"] >= 4
    assert rep["diff_count"] == 0
