"""Apiary product API.

Owns the product Postgres (orgs/users/workspaces/settings). Reads engine state
ONLY through the engine export interface (see app/engine_client.py). Read-only
in this build — the dashboard slice.
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routers import api, auth, fleet, jobs, workspaces

app = FastAPI(
    title="Apiary Product API",
    version="0.2.0",
    description=(
        "Dashboard API with session auth + multi-tenant orgs. Owns product "
        "Postgres; reads engine state over the read-only export interface. "
        "Write-back is a later stage."
    ),
)

# The frontend (Vite dev server) is the only browser origin in this build.
# Credentials must be allowed so the httpOnly session cookie is sent; that
# requires an explicit origin (never "*") per the CORS spec.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(workspaces.router)
app.include_router(jobs.router)
app.include_router(fleet.router)
app.include_router(api.router)


@app.get("/", tags=["meta"])
def root() -> dict:
    return {"service": "apiary-backend", "docs": "/docs", "api": "/api/v1"}
