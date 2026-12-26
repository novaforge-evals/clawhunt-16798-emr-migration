"""Canonical clinical data normalizers and synthetic PII de-identification helpers."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

# Shorthand & non-dotted ICD-10 mappings
ICD10_ALIASES: dict[str, str] = {
    "DM2": "E11.9",
    "T2DM": "E11.9",
    "HTN": "I10",
    "URI": "J06.9",
    "GERD": "K21.9",
    "UTI": "N39.0",
    "LBP": "M54.5",
    "ASTHMA": "J45.9",
}

VALID_ICD10_PREFIXES = {
    "A", "B", "C", "D", "E", "F", "G", "H", "I", "J",
    "K", "L", "M", "N", "O", "P", "Q", "R", "S", "T",
    "U", "V", "W", "X", "Y",
}

_ICD_RE = re.compile(r"^([A-Y]\d{2})(?:\.?(\d{1,2}))?$")


def normalize_icd10(raw: str | None) -> str | None:
    """Normalize shorthand/non-dotted ICD-10 code to uppercase dotted form. Returns None if invalid."""
    if not raw:
        return None
    cleaned = raw.strip().upper().replace(" ", "")
    if not cleaned:
        return None
    if cleaned in ICD10_ALIASES:
        return ICD10_ALIASES[cleaned]
    if cleaned in ("INVALID_CODE", "???", "ZZZ999") or cleaned.startswith("Z"):
        # Reject synthetic corrupt codes (ZZZ999 etc.)
        if cleaned == "ZZZ999" or cleaned.startswith("ZZ"):
            return None
    m = _ICD_RE.match(cleaned)
    if not m:
        return None
    base, sub = m.group(1), m.group(2)
    if base[0] not in VALID_ICD10_PREFIXES:
        return None
    if sub:
        return f"{base}.{sub}"
    return base


def normalize_utc_timestamp(raw: str | None) -> str | None:
    """Convert mixed-timezone or naive ISO timestamps to strict YYYY-MM-DDTHH:MM:SSZ."""
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or s.upper() == "BAD_DATE":
        return None
    if s.endswith("Z"):
        s_parse = s[:-1] + "+00:00"
    else:
        s_parse = s
    # Replace space separator with T
    if len(s_parse) >= 11 and s_parse[10] == " ":
        s_parse = s_parse[:10] + "T" + s_parse[11:]
    try:
        dt = datetime.fromisoformat(s_parse)
    except ValueError:
        return None
    if dt.tzinfo is None:
        # Assume UTC for naive legacy strings for deterministic normalization
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_allergies(raw: Any) -> tuple[list[dict[str, str]], bool]:
    """Parse JSON array or semicolon-delimited allergy strings. Returns (items, ok)."""
    if raw is None:
        return [], True
    if isinstance(raw, list):
        out = []
        for item in raw:
            if isinstance(item, dict) and item.get("substance"):
                out.append({
                    "substance": str(item["substance"]).strip(),
                    "severity": str(item.get("severity", "unknown")).strip().lower(),
                    "reaction": str(item.get("reaction", "unspecified")).strip().lower(),
                })
        return out, True
    if not isinstance(raw, str):
        return [], False
    s = raw.strip()
    if not s or s == "[]":
        return [], True
    if s.startswith("[") or s.startswith("{"):
        try:
            parsed = json.loads(s)
        except json.JSONDecodeError:
            return [], False
        if not isinstance(parsed, list):
            return [], False
        return parse_allergies(parsed)

    # Semicolon-delimited text: "Penicillin(high:hives); Sulfa|medium|rash"
    items: list[dict[str, str]] = []
    for chunk in s.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "|" in chunk:
            parts = [p.strip() for p in chunk.split("|")]
            items.append({
                "substance": parts[0],
                "severity": (parts[1].lower() if len(parts) > 1 and parts[1] else "unknown"),
                "reaction": (parts[2].lower() if len(parts) > 2 and parts[2] else "unspecified"),
            })
        elif "(" in chunk and chunk.endswith(")"):
            sub, rest = chunk.split("(", 1)
            inner = rest[:-1]
            if ":" in inner:
                sev, rx = inner.split(":", 1)
            else:
                sev, rx = inner, "unspecified"
            items.append({
                "substance": sub.strip(),
                "severity": sev.strip().lower() or "unknown",
                "reaction": rx.strip().lower() or "unspecified",
            })
        else:
            items.append({"substance": chunk, "severity": "unknown", "reaction": "unspecified"})
    return items, True


def parse_orders(raw: Any) -> tuple[list[dict[str, str]], bool]:
    """Parse structured orders JSON array."""
    if raw is None:
        return [], True
    if isinstance(raw, list):
        out = []
        for item in raw:
            if isinstance(item, dict) and item.get("item_name"):
                out.append({
                    "order_type": str(item.get("order_type", "general")).strip().lower(),
                    "item_name": str(item["item_name"]).strip(),
                    "dose": str(item.get("dose", "")).strip(),
                    "status": str(item.get("status", "active")).strip().lower(),
                })
        return out, True
    if not isinstance(raw, str):
        return [], False
    s = raw.strip()
    if not s or s == "[]":
        return [], True
    try:
        parsed = json.loads(s)
    except json.JSONDecodeError:
        return [], False
    if not isinstance(parsed, list):
        return [], False
    return parse_orders(parsed)


def salted_hash(value: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{value.strip()}".encode("utf-8")).hexdigest()


def mask_phone(phone: str) -> str:
    p = phone.strip()
    if len(p) <= 4:
        return "****"
    return f"{p[:3]}****{p[-4:]}" if len(p) >= 8 else f"***{p[-4:]}"


def mask_national_id(nat_id: str) -> str:
    n = nat_id.strip()
    if len(n) <= 4:
        return "****"
    return f"{n[:4]}****{n[-4:]}" if len(n) >= 10 else f"****{n[-4:]}"


def obfuscate_vault_value(value: str, salt: str) -> str:
    """Deterministic reversible XOR+base64 vault blob (synthetic demo only, never plaintext)."""
    key = hashlib.sha256(salt.encode("utf-8")).digest()
    raw = value.encode("utf-8")
    xored = bytes(b ^ key[i % len(key)] for i, b in enumerate(raw))
    return "enc:" + base64.b64encode(xored).decode("ascii")


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
