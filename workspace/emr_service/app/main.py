"""Legacy EMR FastAPI application entrypoint."""
from __future__ import annotations

from fastapi import FastAPI

from .db import get_connection, init_legacy_tables
from .routes import router as v1_router

app = FastAPI(title="Synthetic EMR Service (Legacy Baseline)", version="1.0.0")
app.include_router(v1_router)


@app.on_event("startup")
def _startup() -> None:
    conn = get_connection()
    try:
        init_legacy_tables(conn)
    finally:
        conn.close()


@app.get("/healthz")
def healthz():
    return {"status": "ok", "version": "1.0.0"}
