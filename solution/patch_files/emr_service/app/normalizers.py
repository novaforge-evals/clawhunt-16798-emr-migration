"""Canonical clinical data normalizers, Decimal billing parser, and synthetic PII de-identification."""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Iterable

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

VALID_ICD10_PREFIXES = set("ABCDEFGHIJKLMNOPQRSTUVWXY")
_ICD_RE = re.compile(r"^([A-Y]\d{2})(?:\.?(\d{1,2}))?$")
_SYN_ID_RE = re.compile(r"SYN-ID-[A-Z0-9_-]+", re.IGNORECASE | re.ASCII)
_CN_ID_RE = re.compile(r"(?<!\d)(?:\d{17}[\dXx]|\d{15})(?!\d)")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:"
    r"(?:\+?86[ .-]?)?1[3-9]\d[ .-]?\d{4}[ .-]?\d{4}"
    r"|0\d{2,3}[ .-]\d{7,8}"
    r"|(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}"
    r")(?!\d)"
)
_NDC_PREFIX = re.compile(r"(?<![A-Za-z])NDC\s*[:#-]?\s*$", re.IGNORECASE)


def normalize_icd10(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().upper().replace(" ", "")
    if not cleaned:
        return None
    if cleaned in ICD10_ALIASES:
        return ICD10_ALIASES[cleaned]
    if cleaned in ("INVALID_CODE", "???", "ZZZ999") or cleaned.startswith("ZZ"):
        return None
    m = _ICD_RE.match(cleaned)
    if not m:
        return None
    base, sub = m.group(1), m.group(2)
    if base[0] not in VALID_ICD10_PREFIXES:
        return None
    return f"{base}.{sub}" if sub else base


def normalize_utc_timestamp(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or s.upper() == "BAD_DATE":
        return None
    s_parse = s[:-1] + "+00:00" if s.endswith("Z") else s
    if len(s_parse) >= 11 and s_parse[10] == " ":
        s_parse = s_parse[:10] + "T" + s_parse[11:]
    try:
        dt = datetime.fromisoformat(s_parse)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_amount_cents(raw: Any) -> int | None:
    """Strictly convert decimal currency string to integer cents using Decimal ROUND_HALF_UP."""
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "")
    if s.startswith("$"):
        s = s[1:].strip()
    if not s:
        return None
    try:
        dec = Decimal(s)
        if not dec.is_finite() or dec < 0:
            return None
        # Quantize before scaling, then enforce SQLite's signed INTEGER limit.
        cents = int(dec.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
        return cents if cents <= 2**63 - 1 else None
    except InvalidOperation:
        return None


def parse_allergies(raw: Any) -> tuple[list[dict[str, str]], bool]:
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

    items: list[dict[str, str]] = []
    for chunk in s.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "|" in chunk:
            parts = [p.strip() for p in chunk.split("|")]
            items.append({
                "substance": parts[0],
                "severity": parts[1].lower() if len(parts) > 1 and parts[1] else "unknown",
                "reaction": parts[2].lower() if len(parts) > 2 and parts[2] else "unspecified",
            })
        elif "(" in chunk and chunk.endswith(")"):
            sub, rest = chunk.split("(", 1)
            inner = rest[:-1]
            sev, rx = inner.split(":", 1) if ":" in inner else (inner, "unspecified")
            items.append({
                "substance": sub.strip(),
                "severity": sev.strip().lower() or "unknown",
                "reaction": rx.strip().lower() or "unspecified",
            })
        else:
            items.append({"substance": chunk, "severity": "unknown", "reaction": "unspecified"})
    return items, True


def parse_orders(raw: Any) -> tuple[list[dict[str, str]], bool]:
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


def mask_address(addr: str) -> str:
    a = addr.strip()
    if not a:
        return ""
    parts = a.split(",")
    # Keep only coarse synthetic district suffix, mask street/number
    if len(parts) >= 2:
        return f"***, {parts[-1].strip()}"
    return f"{a[:2]}***" if len(a) > 2 else "***"


def obfuscate_vault_value(value: str, salt: str) -> str:
    key = hashlib.sha256(salt.encode("utf-8")).digest()
    raw = value.encode("utf-8")
    xored = bytes(b ^ key[i % len(key)] for i, b in enumerate(raw))
    return "enc:" + base64.b64encode(xored).decode("ascii")


def redact_free_text_pii(text: str, known_values: Iterable[str] = ()) -> str:
    """Redact known patient PII literals and synthetic phone/ID patterns in free-text audit fields."""
    if not text:
        return text
    redacted = text
    cleaned_vals = sorted({str(v).strip() for v in known_values if v and str(v).strip()}, key=len, reverse=True)
    for val in cleaned_vals:
        if len(val) < 5:
            # Short codes must not match inside dates, doses or ordinary words.
            if val.casefold() in {"-", "na", "n/a", "none", "null"}:
                continue
            if redacted.strip() == val:
                return "[REDACTED_PII]"
            label = r"((?<![a-zA-Z])(?:phone|tel|id|addr(?:ess)?|电话|地址|证件)\s*[:=：]?\s*)"
            redacted = re.sub(label + re.escape(val) + r"(?![a-zA-Z0-9])",
                              r"\1[REDACTED_PII]", redacted, flags=re.I)
        else:
            redacted = redacted.replace(val, "[REDACTED_PII]")
    redacted = _SYN_ID_RE.sub("[REDACTED_ID]", redacted)
    redacted = _CN_ID_RE.sub("[REDACTED_ID]", redacted)

    def mask_match(match: re.Match) -> str:
        if _NDC_PREFIX.search(match.string, 0, match.start()):
            return match.group()
        return "[REDACTED_PHONE]"

    return _PHONE_RE.sub(mask_match, redacted)


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
