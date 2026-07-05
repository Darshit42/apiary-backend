"""Request dependencies. Tenancy lives in app/tenancy.py — this module maps
the tenant context onto the shapes the routers consume (current user,
workspace, engine client). Workspace resolution goes through the org-scoped
session, so it can only ever see the acting org's workspaces.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.engine_client import EngineClient
from app.models import Workspace
from app.tenancy import TenantContext, get_org_db, get_tenant_context


@dataclass
class CurrentUser:
    email: str
    # Later: id, scopes — populated from a verified token (Stage 2).


@dataclass
class WorkspaceCtx:
    id: str
    name: str
    engine_export_url: str


def get_current_user(ctx: TenantContext = Depends(get_tenant_context)) -> CurrentUser:
    return CurrentUser(email=ctx.user_email)


def get_workspace(db: Session = Depends(get_org_db)) -> WorkspaceCtx:
    # The session is org-bound: this select can only return the acting org's
    # workspaces. Later a path/header picks among them; for now the earliest.
    ws = db.execute(
        select(Workspace).order_by(Workspace.created_at).limit(1)
    ).scalar_one_or_none()
    if ws is None:
        # Org has no workspace yet — synthetic default so the dashboard renders.
        return WorkspaceCtx(id="default", name="default",
                            engine_export_url=settings.engine_export_url)
    return WorkspaceCtx(
        id=str(ws.id), name=ws.name,
        engine_export_url=ws.engine_export_url or settings.engine_export_url,
    )


def get_engine(ws: WorkspaceCtx = Depends(get_workspace)) -> Iterator[EngineClient]:
    # The engine client is bound to the resolved workspace's engine endpoint.
    yield EngineClient(base_url=ws.engine_export_url)
