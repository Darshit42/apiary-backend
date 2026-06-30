"""Apiary product API.

Owns the product Postgres (orgs/users/workspaces/settings). Reads engine state
ONLY through the engine export interface (see app/engine_client.py). Read-only
in this build — the dashboard slice.
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import api

app = FastAPI(
    title="Apiary Product API",
    version="0.1.0",
    description=(
        "Read-only dashboard API. Owns product Postgres; reads engine state over "
        "the read-only export interface. Auth, multi-tenant, and write-back are "
        "later stages."
    ),
)

# The frontend (Vite dev server) is the only browser origin in this build.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_methods=["GET"],
    allow_headers=["*"],
)

app.include_router(api.router)


@app.get("/", tags=["meta"])
def root() -> dict:
    return {"service": "apiary-backend", "docs": "/docs", "api": "/api/v1"}
