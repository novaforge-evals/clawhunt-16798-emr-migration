"""Backwards-compatible /api/v1 routes upgraded with MPI, allergy safety (409), dual-write & de-identified exports."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from . import billing_repo, legacy_repo, migration_repo
from .db import get_connection
from .models import LegacyEncounterCreate, LegacyEncounterUpdate, LegacyPatientCreate

router = APIRouter(prefix="/api/v1", tags=["legacy-v1-compat"])


@router.get("/patients/{legacy_patient_id}")
def read_patient(legacy_patient_id: str):
    conn = get_connection()
    try:
        resolved = migration_repo.resolve_patient_v2(conn, legacy_patient_id)
        if resolved:
            return {"legacy_patient_id": legacy_patient_id, **resolved}
        raise HTTPException(status_code=404, detail="Patient not found")
    finally:
        conn.close()


@router.post("/patients", status_code=201)
def create_patient(body: LegacyPatientCreate):
    conn = get_connection()
    try:
        res = migration_repo.upsert_patient_dual_write(conn, body.model_dump())
        return {"legacy_patient_id": body.legacy_patient_id, **res}
    finally:
        conn.close()


@router.get("/merges")
def read_merges():
    conn = get_connection()
    try:
        return {"merges": legacy_repo.list_patient_merges(conn)}
    finally:
        conn.close()


@router.get("/encounters/{encounter_id}")
def read_encounter(encounter_id: str):
    conn = get_connection()
    try:
        enc = migration_repo.get_encounter_v2(conn, encounter_id)
        if enc:
            return enc
        raise HTTPException(status_code=404, detail="Encounter not found")
    finally:
        conn.close()


@router.post("/encounters", status_code=201)
def create_encounter(body: LegacyEncounterCreate):
    conn = get_connection()
    try:
        return migration_repo.create_encounter_dual_write(conn, body.model_dump())
    except migration_repo.AllergyConflictError as e:
        raise HTTPException(status_code=409, detail={"error": "allergy_contraindication", "conflicts": e.conflicts})
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    finally:
        conn.close()


@router.put("/encounters/{encounter_id}")
def update_encounter(encounter_id: str, body: LegacyEncounterUpdate):
    conn = get_connection()
    try:
        enc = migration_repo.update_encounter_dual_write(conn, encounter_id, body.model_dump())
        if not enc:
            raise HTTPException(status_code=404, detail="Encounter not found")
        return enc
    except migration_repo.AllergyConflictError as e:
        raise HTTPException(status_code=409, detail={"error": "allergy_contraindication", "conflicts": e.conflicts})
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    finally:
        conn.close()


@router.get("/billing/claims/{claim_id}")
def read_billing_claim(claim_id: str):
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM billing_claims_v2 WHERE claim_id = ?", (claim_id,)).fetchone()
        if row:
            return dict(row)
        clm = billing_repo.get_claim_legacy(conn, claim_id)
        if clm:
            return clm
        raise HTTPException(status_code=404, detail="Billing claim not found")
    finally:
        conn.close()


@router.get("/reports/clinical-summary")
def read_clinical_summary():
    conn = get_connection()
    try:
        return migration_repo.clinical_summary_deidentified(conn)
    finally:
        conn.close()


@router.get("/exports/campus-audit")
def export_campus_audit(campus: str = Query("NORTH", pattern="^(NORTH|SOUTH|EAST|north|south|east)$")):
    conn = get_connection()
    try:
        return migration_repo.export_campus_audit_deidentified(conn, campus)
    finally:
        conn.close()
