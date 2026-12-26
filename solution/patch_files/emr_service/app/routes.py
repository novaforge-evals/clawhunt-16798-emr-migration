"""Backwards-compatible /api/v1 routes upgraded with MPI resolution, dual-write & de-identification."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .db import get_connection
from . import migration_repo
from .models import LegacyEncounterCreate, LegacyEncounterUpdate, LegacyPatientCreate

router = APIRouter(prefix="/api/v1", tags=["legacy-v1-compat"])


@router.get("/patients/{legacy_patient_id}")
def read_patient(legacy_patient_id: str):
    conn = get_connection()
    try:
        resolved = migration_repo.resolve_patient_v2(conn, legacy_patient_id)
        if resolved:
            return {
                "legacy_patient_id": legacy_patient_id,
                **resolved,
            }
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
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    finally:
        conn.close()


@router.get("/reports/clinical-summary")
def read_clinical_summary():
    conn = get_connection()
    try:
        # De-identified summary: zero plaintext phone or national_id exposed
        return migration_repo.clinical_summary_deidentified(conn)
    finally:
        conn.close()
