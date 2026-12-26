"""Legacy /api/v1 routes."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from . import audit_export, billing_repo, legacy_repo
from .db import get_connection
from .models import LegacyEncounterCreate, LegacyEncounterUpdate, LegacyPatientCreate

router = APIRouter(prefix="/api/v1", tags=["legacy-v1"])


@router.get("/patients/{legacy_patient_id}")
def read_patient(legacy_patient_id: str):
    conn = get_connection()
    try:
        patient = legacy_repo.get_patient(conn, legacy_patient_id)
        if not patient:
            raise HTTPException(status_code=404, detail="Patient not found")
        return patient
    finally:
        conn.close()


@router.post("/patients", status_code=201)
def create_patient(body: LegacyPatientCreate):
    conn = get_connection()
    try:
        return legacy_repo.create_patient(conn, body.model_dump())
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
        enc = legacy_repo.get_encounter(conn, encounter_id)
        if not enc:
            raise HTTPException(status_code=404, detail="Encounter not found")
        enc["attachments"] = legacy_repo.list_attachments_for_encounter(conn, encounter_id)
        return enc
    finally:
        conn.close()


@router.post("/encounters", status_code=201)
def create_encounter(body: LegacyEncounterCreate):
    conn = get_connection()
    try:
        if not legacy_repo.get_patient(conn, body.legacy_patient_id):
            raise HTTPException(status_code=404, detail="Patient not found")
        return legacy_repo.create_encounter(conn, body.model_dump())
    finally:
        conn.close()


@router.put("/encounters/{encounter_id}")
def update_encounter(encounter_id: str, body: LegacyEncounterUpdate):
    conn = get_connection()
    try:
        enc = legacy_repo.update_encounter_inplace(conn, encounter_id, body.model_dump())
        if not enc:
            raise HTTPException(status_code=404, detail="Encounter not found")
        return enc
    finally:
        conn.close()


@router.get("/billing/claims/{claim_id}")
def read_billing_claim(claim_id: str):
    conn = get_connection()
    try:
        clm = billing_repo.get_claim_legacy(conn, claim_id)
        if not clm:
            raise HTTPException(status_code=404, detail="Billing claim not found")
        return clm
    finally:
        conn.close()


@router.get("/reports/clinical-summary")
def read_clinical_summary():
    conn = get_connection()
    try:
        return legacy_repo.clinical_summary_legacy(conn)
    finally:
        conn.close()


@router.get("/exports/campus-audit")
def export_campus_audit(campus: str = Query("NORTH", pattern="^(NORTH|SOUTH|EAST|north|south|east)$")):
    conn = get_connection()
    try:
        return audit_export.export_campus_audit_legacy(conn, campus)
    finally:
        conn.close()
