"""Normalized /api/v2 routes with immutable versions, allergy safety, de-identified exports, billing summary & routing."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from . import migration_repo
from .db import get_connection
from .models import LegacyEncounterCreate, LegacyEncounterUpdate

router = APIRouter(prefix="/api/v2", tags=["emr-v2"])


class RoutingUpdate(BaseModel):
    read_mode: str = Field(pattern="^(legacy|shadow|v2)$")
    dual_write_enabled: bool = True


@router.get("/patients/{id_or_mpi}")
def read_patient_v2(id_or_mpi: str):
    conn = get_connection()
    try:
        pat = migration_repo.resolve_patient_v2(conn, id_or_mpi)
        if not pat:
            raise HTTPException(status_code=404, detail="Patient not found")
        return pat
    finally:
        conn.close()


@router.get("/encounters/{encounter_id}")
def read_encounter_v2(encounter_id: str):
    conn = get_connection()
    try:
        enc = migration_repo.get_encounter_v2(conn, encounter_id)
        if not enc:
            raise HTTPException(status_code=404, detail="Encounter not found")
        return enc
    finally:
        conn.close()


@router.get("/encounters/{encounter_id}/versions")
def read_encounter_versions(encounter_id: str):
    conn = get_connection()
    try:
        if not migration_repo.get_encounter_v2(conn, encounter_id):
            raise HTTPException(status_code=404, detail="Encounter not found")
        return {
            "encounter_id": encounter_id,
            "versions": migration_repo.get_encounter_versions(conn, encounter_id),
        }
    finally:
        conn.close()


@router.post("/encounters", status_code=201)
def create_encounter_v2(body: LegacyEncounterCreate):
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
def update_encounter_v2(encounter_id: str, body: LegacyEncounterUpdate):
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


@router.get("/reports/clinical-summary")
def read_summary_v2():
    conn = get_connection()
    try:
        return migration_repo.clinical_summary_deidentified(conn)
    finally:
        conn.close()


@router.get("/exports/campus-audit")
def export_campus_audit_v2(campus: str = Query("NORTH", pattern="^(NORTH|SOUTH|EAST|north|south|east)$")):
    conn = get_connection()
    try:
        return migration_repo.export_campus_audit_deidentified(conn, campus)
    finally:
        conn.close()


@router.get("/billing/summary")
def read_billing_summary_v2():
    conn = get_connection()
    try:
        return migration_repo.get_billing_summary_v2(conn)
    finally:
        conn.close()


@router.get("/admin/routing")
def get_routing():
    conn = get_connection()
    try:
        return {"campuses": migration_repo.list_routing_flags(conn)}
    finally:
        conn.close()


@router.post("/admin/routing/{campus_code}")
def update_routing(campus_code: str, body: RoutingUpdate):
    conn = get_connection()
    try:
        return migration_repo.set_routing_flag(conn, campus_code, body.read_mode, body.dual_write_enabled)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    finally:
        conn.close()
