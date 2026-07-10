"""Start-fleet control: the dashboard button that runs the hosted fleet against
a workspace's connected repo. Admin-only, org-scoped. Scans + queues jobs
synchronously (fast), then dispatches execution on a background thread; the
dashboard polls /jobs to watch them progress.
"""
from __future__ import annotations

import threading
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents import ClaudeCodeAgent
from app.config import settings
from app.fleet_service import reap_stale_jobs, run_pending_jobs, scan_and_queue
from app.github import GitHubValidationError, list_open_issues
from app.models import Role, Workspace
from app.tenancy import TenantContext, get_org_db, require_role

router = APIRouter(prefix="/api/v1", tags=["fleet"])

# Per-workspace run guard (single process). Prevents overlapping fleet runs.
_running: set[str] = set()
_lock = threading.Lock()


class RunFleetOut(BaseModel):
    started: bool
    scanned: int = 0
    dispatched: int = 0
    detail: str | None = None


class FleetStatusOut(BaseModel):
    running: bool


def _require_ready_ws(db: Session, workspace_id: uuid.UUID) -> Workspace:
    ws = db.get(Workspace, workspace_id)          # org-scoped -> None cross-org
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    if not ws.repo_slug or not ws.assigned_fleet_id:
        raise HTTPException(status_code=400,
                            detail="connect a repo and assign a fleet first")
    return ws


@router.post("/workspaces/{workspace_id}/run-fleet", response_model=RunFleetOut)
def run_fleet(workspace_id: uuid.UUID,
              ctx: TenantContext = Depends(require_role(Role.admin)),
              db: Session = Depends(get_org_db)) -> RunFleetOut:
    ws = _require_ready_ws(db, workspace_id)
    # Self-heal any jobs orphaned by a prior worker/process death before starting.
    reap_stale_jobs(db, ws.id, settings.job_timeout_seconds * 2)
    key = str(ws.id)
    with _lock:
        if key in _running:
            return RunFleetOut(started=False, detail="a fleet run is already in progress")
        _running.add(key)

    try:
        result = scan_and_queue(db, ws, list_open_issues, settings.fleet_max_issues_per_run)
    except GitHubValidationError as exc:
        with _lock:
            _running.discard(key)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception:
        with _lock:
            _running.discard(key)
        raise

    org_id, ws_id = ws.org_id, ws.id
    agent = ClaudeCodeAgent()

    def worker() -> None:
        try:
            run_pending_jobs(org_id, ws_id, agent)
        finally:
            with _lock:
                _running.discard(key)

    if result["dispatched"]:
        threading.Thread(target=worker, daemon=True).start()
    else:
        with _lock:
            _running.discard(key)          # nothing to run

    return RunFleetOut(started=True, scanned=result["scanned"],
                       dispatched=len(result["dispatched"]))


class ResetJobsOut(BaseModel):
    reset: int


@router.post("/workspaces/{workspace_id}/reset-jobs", response_model=ResetJobsOut)
def reset_jobs(workspace_id: uuid.UUID,
               ctx: TenantContext = Depends(require_role(Role.admin)),
               db: Session = Depends(get_org_db)) -> ResetJobsOut:
    """Manual recovery: mark every running/pending job for this workspace as
    failed (unstick orphaned jobs) and clear the in-flight lock, so the user can
    Start Fleet again to retry."""
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    n = reap_stale_jobs(db, ws.id, 0)          # age 0 -> reap all running/pending now
    with _lock:
        _running.discard(str(ws.id))
    return ResetJobsOut(reset=n)


@router.get("/workspaces/{workspace_id}/fleet-status", response_model=FleetStatusOut)
def fleet_status(workspace_id: uuid.UUID,
                 db: Session = Depends(get_org_db)) -> FleetStatusOut:
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    with _lock:
        return FleetStatusOut(running=str(ws.id) in _running)
