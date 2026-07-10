"""Org-scoped workspace product API: list workspaces (with repo + fleet status),
connect a GitHub repo (encrypted PAT, validated, App-ready seam), and assign one
of our preset fleets.

Every query runs on the org-scoped session (get_org_db), so a workspace id from
another org resolves to nothing — isolation is inherited from Stage 1. Writes
(connect/assign) additionally require owner/admin via require_role.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crypto
from app.credentials import masked_status
from app.github import GitHubValidationError, verify_git_access, verify_pat
from app.models import Credential, PresetFleet, Role, Workspace
from app.tenancy import TenantContext, get_org_db, require_role

router = APIRouter(prefix="/api/v1", tags=["workspaces"])


# --------------------------------------------------------------------- DTOs

class FleetOut(BaseModel):
    id: str
    key: str
    name: str
    description: str
    tier: str


class ConnectionOut(BaseModel):
    connected: bool
    provider_type: str | None = None
    last4: str | None = None
    github_login: str | None = None


class WorkspaceOut(BaseModel):
    id: str
    name: str
    slug: str
    repo_slug: str | None
    connection: ConnectionOut
    assigned_fleet: FleetOut | None


class ConnectRepoIn(BaseModel):
    repo_slug: str = Field(min_length=3, max_length=200)
    pat: str = Field(min_length=8, max_length=500)


class AssignFleetIn(BaseModel):
    fleet_id: uuid.UUID


# ----------------------------------------------------------------- helpers

def _fleet_out(f: PresetFleet | None) -> FleetOut | None:
    if f is None:
        return None
    return FleetOut(id=str(f.id), key=f.key, name=f.name,
                    description=f.description, tier=f.tier)


def _workspace_out(db: Session, ws: Workspace) -> WorkspaceOut:
    cred = db.get(Credential, ws.credential_id) if ws.credential_id else None
    return WorkspaceOut(
        id=str(ws.id), name=ws.name, slug=ws.slug, repo_slug=ws.repo_slug,
        connection=ConnectionOut(**masked_status(cred)),
        assigned_fleet=_fleet_out(ws.assigned_fleet),
    )


def _require_workspace(db: Session, workspace_id: uuid.UUID) -> Workspace:
    # Org-scoped session: another org's workspace resolves to None -> 404.
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    return ws


# ---------------------------------------------------------------- endpoints

@router.get("/fleets", response_model=list[FleetOut])
def list_fleets(db: Session = Depends(get_org_db)) -> list[FleetOut]:
    # Global read-only catalog (not org-owned): same list for every org.
    rows = db.execute(select(PresetFleet).order_by(PresetFleet.created_at)).scalars().all()
    return [_fleet_out(f) for f in rows]


@router.get("/workspaces", response_model=list[WorkspaceOut])
def list_workspaces(db: Session = Depends(get_org_db)) -> list[WorkspaceOut]:
    rows = db.execute(select(Workspace).order_by(Workspace.created_at)).scalars().all()
    return [_workspace_out(db, ws) for ws in rows]


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceOut)
def get_workspace(workspace_id: uuid.UUID, db: Session = Depends(get_org_db)) -> WorkspaceOut:
    return _workspace_out(db, _require_workspace(db, workspace_id))


@router.post("/workspaces/{workspace_id}/connect-repo", response_model=WorkspaceOut)
def connect_repo(workspace_id: uuid.UUID, body: ConnectRepoIn,
                 ctx: TenantContext = Depends(require_role(Role.admin)),
                 db: Session = Depends(get_org_db)) -> WorkspaceOut:
    ws = _require_workspace(db, workspace_id)

    # Validate BEFORE storing: never persist an invalid/under-scoped credential.
    try:
        access = verify_pat(body.pat, body.repo_slug)
        # Ground-truth git check — catches a token that passes the REST metadata
        # check but lacks Contents (can't actually clone/push).
        verify_git_access(body.pat, body.repo_slug)
    except GitHubValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    cred = db.get(Credential, ws.credential_id) if ws.credential_id else None
    if cred is None:
        cred = Credential(workspace_id=ws.id, provider_type="pat", ciphertext="", last4="")
        db.add(cred)
        db.flush()
    # Store ONLY the encrypted token + a last-4 for display. Plaintext is dropped.
    cred.provider_type = "pat"
    cred.ciphertext = crypto.encrypt(body.pat)
    cred.last4 = body.pat[-4:]
    cred.github_login = access.login
    ws.repo_slug = access.repo_slug
    ws.credential_id = cred.id
    db.commit()
    return _workspace_out(db, ws)


@router.post("/workspaces/{workspace_id}/assign-fleet", response_model=WorkspaceOut)
def assign_fleet(workspace_id: uuid.UUID, body: AssignFleetIn,
                 ctx: TenantContext = Depends(require_role(Role.admin)),
                 db: Session = Depends(get_org_db)) -> WorkspaceOut:
    ws = _require_workspace(db, workspace_id)
    fleet = db.get(PresetFleet, body.fleet_id)
    if fleet is None:
        raise HTTPException(status_code=404, detail="unknown preset fleet")
    ws.assigned_fleet = fleet  # sets assigned_fleet_id + populates the relationship
    db.commit()
    return _workspace_out(db, ws)
