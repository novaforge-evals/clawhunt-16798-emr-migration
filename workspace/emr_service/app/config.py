"""Runtime configuration for the synthetic EMR service."""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[3] / "data" / "emr.db"


def get_db_path() -> str:
    return os.environ.get("EMR_DB_PATH", str(DEFAULT_DB))


def get_pii_salt() -> str:
    return os.environ.get("EMR_PII_SALT", "harbor-emr-synthetic-salt-v1")
