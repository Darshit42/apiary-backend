"""Fleet run: scan a workspace's repo for open issues, classify them, and
dispatch fix jobs to the hosted executor. This is what the dashboard's "Start
Fleet" button triggers. Everything is org-scoped (Stage-1 layer).

Split in two so the HTTP request stays fast: `scan_and_queue` (sync — one API
call + create pending jobs) and `run_pending_jobs` (slow — the actual
checkout/agent/tests/PR, run in a background thread with its own session).
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents import predict_paths
from app.credentials import provider_for_workspace
from app.db import SessionLocal
from app.executor.base import AgentStrategy
from app.jobs_service import classify_issue, create_job, run_fix_job, scan_issue
from app.models import Job, Workspace
from app.tenancy import bind_org

IssueLister = Callable[[str, str, int], list[dict]]

# Issues with a job already in one of these states are not re-dispatched.
_ACTIVE = ("pending", "running", "pr_opened")


def reap_stale_jobs(db: Session, ws_id, max_age_seconds: float) -> int:
    """Mark jobs stuck in running/pending past `max_age_seconds` as failed — a
    self-heal for jobs orphaned by a worker/process death. Returns count reaped."""
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)
    stale = db.execute(
        select(Job).where(Job.workspace_id == ws_id, Job.status.in_(("running", "pending")),
                          Job.created_at < cutoff)
    ).scalars().all()
    for job in stale:
        job.status = "failed"
        job.outcome = "error"
        job.error = "job did not finish (worker interrupted); reaped as stale"
        job.finished_at = datetime.now(timezone.utc)
    if stale:
        db.commit()
    return len(stale)


def scan_and_queue(db: Session, ws: Workspace, lister: IssueLister,
                   max_issues: int) -> dict:
    """Scan open issues, classify, and create pending jobs for fleet-routed ones
    that aren't already active. Returns {scanned, dispatched:[job_id,...]}."""
    provider = provider_for_workspace(db, ws)
    token = provider.get_token() if provider else None
    issues_data = lister(token or "", ws.repo_slug or "", max_issues)

    dispatched: list[str] = []
    for d in issues_data:
        issue = scan_issue(db, ws, d["number"], d["title"],
                           predict_paths(d["title"], d.get("body", "")))
        route = classify_issue(issue)
        if route != "fleet":
            continue
        active = db.execute(
            select(Job).where(Job.issue_id == issue.id, Job.status.in_(_ACTIVE))
        ).first()
        if active:
            continue                       # already fixed / in flight — idempotent
        job = create_job(db, ws, issue)
        dispatched.append(str(job.id))
    db.commit()
    return {"scanned": len(issues_data), "dispatched": dispatched}


def run_pending_jobs(org_id, ws_id, agent: AgentStrategy) -> None:
    """Run every pending job for a workspace. Own session (background thread)."""
    db = bind_org(SessionLocal(), org_id)
    try:
        pending = db.execute(
            select(Job).where(Job.workspace_id == ws_id, Job.status == "pending")
            .order_by(Job.created_at)
        ).scalars().all()
        for job in pending:
            try:
                run_fix_job(db, job, agent)
            except Exception as exc:  # noqa: BLE001 — one bad job shouldn't stop the run
                job.status = "failed"
                job.outcome = "error"
                job.error = str(exc)[:900]
                db.commit()
    finally:
        db.close()
