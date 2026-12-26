"""Upgraded EMR FastAPI application supporting v1 compat + v2 versioned de-identified APIs."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from .db import get_connection, init_v2_schema
from .routes import router as v1_router
from .routes_v2 import router as v2_router


@asynccontextmanager
async def _lifespan(_: FastAPI):
    conn = get_connection()
    try:
        init_v2_schema(conn)
    finally:
        conn.close()
    yield


app = FastAPI(title="Synthetic EMR Service (Migrated v2)", version="2.0.0", lifespan=_lifespan)
app.include_router(v1_router)
app.include_router(v2_router)


@app.get("/healthz")
def healthz():
    return {"status": "ok", "version": "2.0.0"}
