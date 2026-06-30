"""Request dependencies, including the auth and multi-tenant SEAMS.

Auth and orgs/workspaces are a later stage. For this read-only slice we stub a
single dev user and resolve a single workspace (the first one seeded, else a
synthetic default). The shapes are real so the later stages slot in without
changing the routers.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.engine_client import EngineClient
from app.models import Workspace


@dataclass
class CurrentUser:
    email: str
    # Later: id, org_id, role, scopes — populated from a verified token.


@dataclass
class WorkspaceCtx:
    id: str
    name: str
    engine_export_url: str


def get_current_user() -> CurrentUser:
    # SEAM: replace with real token verification later. Single stub dev user now.
    return CurrentUser(email=settings.dev_user_email)


def get_workspace(db: Session = Depends(get_db)) -> WorkspaceCtx:
    # SEAM: later this is scoped by the authenticated user + path/header. For now
    # pick the first seeded workspace, falling back to a synthetic default so the
    # dashboard works before any product seed exists.
    try:
        ws = db.execute(
            select(Workspace).order_by(Workspace.created_at).limit(1)
        ).scalar_one_or_none()
    except Exception:  # noqa: BLE001 — product DB not provisioned yet: use default
        return WorkspaceCtx(id="default", name="default",
                            engine_export_url=settings.engine_export_url)
    if ws is None:
        return WorkspaceCtx(id="default", name="default",
                            engine_export_url=settings.engine_export_url)
    return WorkspaceCtx(
        id=str(ws.id), name=ws.name,
        engine_export_url=ws.engine_export_url or settings.engine_export_url,
    )


def get_engine(ws: WorkspaceCtx = Depends(get_workspace)) -> Iterator[EngineClient]:
    # The engine client is bound to the resolved workspace's engine endpoint.
    yield EngineClient(base_url=ws.engine_export_url)
