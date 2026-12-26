"""Pydantic schemas for the multi-campus EMR API."""
from __future__ import annotations

from typing import Any
from pydantic import BaseModel, Field


class LegacyPatientCreate(BaseModel):
    legacy_patient_id: str
    synthetic_identity_key: str
    campus_code: str = Field(pattern="^(NORTH|SOUTH|EAST)$")
    full_name: str
    birth_date: str
    sex: str
    phone: str
    national_id: str
    home_address: str = ""
    allergies_raw: str = "[]"
    created_at: str = "2026-12-01T00:00:00Z"


class LegacyEncounterCreate(BaseModel):
    encounter_id: str | None = None
    legacy_patient_id: str
    campus_code: str = Field(pattern="^(NORTH|SOUTH|EAST)$")
    diagnosis_code: str
    diagnosis_text: str
    clinical_notes: str = ""
    allergies: list[dict[str, Any]] = Field(default_factory=list)
    orders: list[dict[str, Any]] = Field(default_factory=list)
    status: str = "active"
    admitted_at: str = "2026-12-01T08:00:00Z"
    editor_id: str = "system"
    change_reason: str = "initial"
    idempotency_key: str | None = None
    override_reason: str | None = None


class LegacyEncounterUpdate(BaseModel):
    diagnosis_code: str
    diagnosis_text: str
    clinical_notes: str = ""
    allergies: list[dict[str, Any]] | None = None
    orders: list[dict[str, Any]] | None = None
    status: str | None = None
    updated_at: str | None = None
    editor_id: str = "clinician"
    change_reason: str = "amendment"
    idempotency_key: str | None = None
    override_reason: str | None = None


class LegacyBillingClaimCreate(BaseModel):
    claim_id: str
    encounter_id: str
    legacy_patient_id: str
    campus_code: str = Field(pattern="^(NORTH|SOUTH|EAST)$")
    diagnosis_code: str
    amount_raw: str
    currency: str = "USD"
    status: str = "submitted"
    billed_at: str = "2026-12-01T12:00:00Z"
