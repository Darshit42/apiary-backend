"""Per-org fix-job views for the dashboard. Real hosted-executor run records
(the jobs table), org-scoped by the Stage-1 isolation layer — an org only ever
sees its own runs.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Issue, Job
from app.tenancy import get_org_db

router = APIRouter(prefix="/api/v1", tags=["jobs"])


class JobOut(BaseModel):
    id: str
    workspace_id: str
    issue_number: int | None
    issue_title: str | None
    execution_mode: str
    status: str
    outcome: str | None
    tests_passed: bool | None
    files_changed: list[str]
    lines_added: int
    lines_removed: int
    tokens: int
    cost: float
    pr_url: str | None
    veto_reason: str | None
    error: str | None
    created_at: str | None
    started_at: str | None
    finished_at: str | None


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(db: Session = Depends(get_org_db)) -> list[JobOut]:
    # Org-scoped session: only this org's jobs (and issues) are visible.
    rows = db.execute(select(Job).order_by(Job.created_at.desc())).scalars().all()
    issues = {i.id: i for i in db.execute(select(Issue)).scalars().all()}
    out: list[JobOut] = []
    for j in rows:
        issue = issues.get(j.issue_id)
        out.append(JobOut(
            id=str(j.id),
            workspace_id=str(j.workspace_id),
            issue_number=issue.number if issue else None,
            issue_title=issue.title if issue else None,
            execution_mode=j.execution_mode, status=j.status, outcome=j.outcome,
            tests_passed=j.tests_passed, files_changed=list(j.files_changed or []),
            lines_added=j.lines_added, lines_removed=j.lines_removed,
            tokens=j.tokens, cost=j.cost, pr_url=j.pr_url,
            veto_reason=j.veto_reason, error=j.error,
            created_at=j.created_at.isoformat() if j.created_at else None,
            started_at=j.started_at.isoformat() if j.started_at else None,
            finished_at=j.finished_at.isoformat() if j.finished_at else None,
        ))
    return out
