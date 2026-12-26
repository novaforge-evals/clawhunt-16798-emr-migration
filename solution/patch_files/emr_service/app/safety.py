"""Cross-campus allergy–medication safety check with drug-class cross-reactivity."""
from __future__ import annotations

from typing import Any

# Drug class mappings for contraindication checks
ALLERGY_DRUG_CLASSES: dict[str, set[str]] = {
    "penicillin": {"penicillin", "amoxicillin", "ampicillin", "piperacillin"},
    "sulfa": {"sulfa", "sulfamethoxazole", "tmp-smx", "bactrim"},
    "ibuprofen": {"ibuprofen", "naproxen", "nsaid", "aspirin", "ketorolac"},
    "nsaid": {"ibuprofen", "naproxen", "nsaid", "aspirin", "ketorolac"},
    "aspirin": {"ibuprofen", "naproxen", "nsaid", "aspirin", "ketorolac"},
    "peanuts": {"peanuts", "peanut"},
    "latex": {"latex"},
}


def find_allergy_conflicts(
    orders: list[dict[str, Any]],
    patient_allergies: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Return list of contraindicated medication orders against unified MPI allergies."""
    if not orders or not patient_allergies:
        return []
    allergen_names = [str(a.get("substance", "")).strip() for a in patient_allergies if a.get("substance")]
    conflicts: list[dict[str, str]] = []
    for od in orders:
        if str(od.get("order_type", "")).strip().lower() != "medication":
            continue
        med_name = str(od.get("item_name", "")).strip()
        med_l = med_name.lower()
        for allergen in allergen_names:
            al_l = allergen.lower()
            matched_class = ALLERGY_DRUG_CLASSES.get(al_l, {al_l})
            if med_l == al_l or med_l in matched_class or any(tok in med_l for tok in matched_class):
                conflicts.append({
                    "allergen": allergen,
                    "medication": med_name,
                    "reason": f"Cross-reactivity conflict between recorded allergy '{allergen}' and medication '{med_name}'",
                })
    return conflicts
