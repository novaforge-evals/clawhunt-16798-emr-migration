"""Concurrent multi-campus traffic generator for testing zero-downtime migration."""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from emr_service.app.main import app  # noqa: E402


def run_traffic(count: int = 30, workers: int = 4) -> dict:
    client = TestClient(app)

    def _op(i: int) -> tuple[str, int]:
        resp = client.post(
            "/api/v1/encounters",
            json={
                "encounter_id": f"ENC-CONC-{i:04d}",
                "legacy_patient_id": f"PAT-N-0001",
                "campus_code": "NORTH",
                "diagnosis_code": "j069" if i % 2 == 0 else "DM2",
                "diagnosis_text": "Concurrent write test",
                "clinical_notes": f"Traffic op {i}",
                "allergies": [{"substance": "Penicillin", "severity": "high", "reaction": "hives"}],
                "orders": [{"order_type": "lab", "item_name": "CBC Panel", "dose": "1x", "status": "ordered"}],
                "idempotency_key": f"idem-conc-{i:04d}",
            },
        )
        return (f"ENC-CONC-{i:04d}", resp.status_code)

    results = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_op, i) for i in range(1, count + 1)]
        for f in as_completed(futs):
            results.append(f.result())
    ok = sum(1 for _, code in results if code in (200, 201))
    return {"total": count, "ok": ok, "failed": count - ok}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--count", type=int, default=30)
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args()
    print(json.dumps(run_traffic(a.count, a.workers)))
