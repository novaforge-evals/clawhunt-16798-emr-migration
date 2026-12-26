"""Legacy clinical safety module (stub: performs NO cross-campus allergy checks)."""
from __future__ import annotations

from typing import Any


def check_medication_allergies_legacy(orders: list[dict[str, Any]], allergies: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Deficiency: intentionally unimplemented in the legacy baseline."""
    _ = (orders, allergies)
    return []
