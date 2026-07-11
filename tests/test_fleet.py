"""Fleet run: scan -> classify -> dispatch -> execute, org-scoped and idempotent.
Uses a fake issue lister + scripted agent against a local dogfood repo (no real
GitHub / no real Claude). Also checks the endpoint's role + readiness guards.
"""
from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete, select

import app.routers.fleet as fleet_router
from app.db import SessionLocal
from app.fleet_service import run_pending_jobs, scan_and_queue
from app.models import Job, Org, Workspace
from app.tenancy import bind_org, unscoped_session
from tests.dogfood import FixAgent, make_dogfood


@pytest.fixture()
def dogfood_ws():
    org_ids: list[uuid.UUID] = []

    def _make():
        repo = make_dogfood(Path(tempfile.mkdtemp()))
        with unscoped_session() as db:
            org = Org(name="O", slug=f"o-{uuid.uuid4().hex[:10]}")
            db.add(org)
            db.flush()
            ws = Workspace(org_id=org.id, name="main", slug="main",
                           repo_slug=repo.as_uri(), base_branch="main",
                           execution_mode="hosted",
                           assigned_fleet_id=None)
            db.add(ws)
            db.commit()
            org_ids.append(org.id)
            return org.id, ws.id, repo

    yield _make
    with unscoped_session() as db:
        db.execute(delete(Org).where(Org.id.in_(org_ids)))
        db.commit()


def _lister(issues):
    return lambda token, slug, limit: issues[:limit]


def test_scan_queue_dispatch_runs_a_fix(dogfood_ws):
    org_id, ws_id, _ = dogfood_ws()
    lister = _lister([{"number": 1, "title": "add() is wrong", "body": "see calc.py"}])

    db = bind_org(SessionLocal(), org_id)
    try:
        ws = db.get(Workspace, ws_id)
        res = scan_and_queue(db, ws, lister, max_issues=5)
        assert res["scanned"] == 1
        assert len(res["dispatched"]) == 1
        # a pending job now exists
        pend = db.execute(select(Job).where(Job.workspace_id == ws_id,
                                            Job.status == "pending")).scalars().all()
        assert len(pend) == 1
    finally:
        db.close()

    # background runner (own session) executes it end-to-end
    run_pending_jobs(org_id, ws_id, FixAgent())

    db = bind_org(SessionLocal(), org_id)
    try:
        job = db.execute(select(Job).where(Job.workspace_id == ws_id)).scalar_one()
        assert job.status == "pr_opened"
        assert job.outcome == "fixed"
        assert job.pr_url is not None and job.pr_url.startswith("branch:apiary/issue-1")
    finally:
        db.close()


def test_scan_is_idempotent(dogfood_ws):
    org_id, ws_id, _ = dogfood_ws()
    lister = _lister([{"number": 1, "title": "add() is wrong", "body": "calc.py"}])
    db = bind_org(SessionLocal(), org_id)
    try:
        ws = db.get(Workspace, ws_id)
        first = scan_and_queue(db, ws, lister, 5)
        assert len(first["dispatched"]) == 1
        # re-scan while the job is still pending -> no duplicate dispatch
        again = scan_and_queue(db, ws, lister, 5)
        assert again["dispatched"] == []
    finally:
        db.close()


def test_protected_path_issue_escalates_not_dispatched(dogfood_ws):
    org_id, ws_id, _ = dogfood_ws()
    lister = _lister([{"number": 9, "title": "update CI", "body": "edit .github/workflows/ci.yml"}])
    db = bind_org(SessionLocal(), org_id)
    try:
        ws = db.get(Workspace, ws_id)
        res = scan_and_queue(db, ws, lister, 5)
        assert res["dispatched"] == []           # protected path -> escalate, not fleet
    finally:
        db.close()


# ------------------------------------------------------- endpoint guards

def test_run_fleet_requires_ready_workspace(dogfood_ws):
    # No assigned fleet -> the readiness guard raises (endpoint returns 400).
    from fastapi import HTTPException

    from app.routers.fleet import _require_ready_ws
    org_id, ws_id, _ = dogfood_ws()
    db = bind_org(SessionLocal(), org_id)
    try:
        with pytest.raises(HTTPException) as exc:
            _require_ready_ws(db, ws_id)
        assert exc.value.status_code == 400
    finally:
        db.close()


def test_run_fleet_endpoint_started_with_zero_issues(two_orgs, login, monkeypatch):
    # Point the endpoint's lister at an empty repo so no real work runs, and the
    # dev fixture org has a ready workspace (repo + fleet).
    monkeypatch.setattr(fleet_router, "list_open_issues", lambda t, s, n: [])
    c = login(two_orgs.a.owner.email)
    r = c.post(f"/api/v1/workspaces/{two_orgs.a.workspace.id}/run-fleet")
    assert r.status_code == 200
    body = r.json()
    assert body["started"] is True and body["dispatched"] == 0


def test_member_cannot_run_fleet(two_orgs, login, monkeypatch):
    monkeypatch.setattr(fleet_router, "list_open_issues", lambda t, s, n: [])
    c = login(two_orgs.both_orgs_user.email)
    c.post("/api/v1/auth/switch-org", json={"org_id": str(two_orgs.b.org.id)})
    r = c.post(f"/api/v1/workspaces/{two_orgs.b.workspace.id}/run-fleet")
    assert r.status_code == 403


def test_run_fleet_cross_org_workspace_404(two_orgs, login, monkeypatch):
    monkeypatch.setattr(fleet_router, "list_open_issues", lambda t, s, n: [])
    c = login(two_orgs.a.owner.email)              # org A owner
    r = c.post(f"/api/v1/workspaces/{two_orgs.b.workspace.id}/run-fleet")  # org B ws
    assert r.status_code == 404
