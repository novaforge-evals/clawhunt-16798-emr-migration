"""Legacy billing claims repository (intentionally uses raw decimal strings & naive float math)."""
from __future__ import annotations

import sqlite3
from typing import Any


def get_claim_legacy(conn: sqlite3.Connection, claim_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM legacy_billing_claims WHERE claim_id = ?",
        (claim_id,),
    ).fetchone()
    return dict(row) if row else None


def list_claims_by_campus_legacy(conn: sqlite3.Connection, campus_code: str, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM legacy_billing_claims WHERE campus_code = ? ORDER BY claim_id LIMIT ?",
        (campus_code.upper(), limit),
    ).fetchall()
    return [dict(r) for r in rows]


def billing_totals_legacy_naive(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute("SELECT amount_raw FROM legacy_billing_claims").fetchall()
    total = 0.0
    unparseable = 0
    for r in rows:
        raw = str(r["amount_raw"]).strip().lstrip("$")
        try:
            total += float(raw)
        except ValueError:
            unparseable += 1
    return {
        "source": "legacy_naive_float",
        "claim_count": len(rows),
        "unparseable_count": unparseable,
        "total_amount_float": total,
    }
