"""Control-plane job orchestration: scan -> classify -> execute -> enforce -> PR.

Every function takes the ORG-SCOPED session, so all engine state (issues, jobs)
is filtered to the acting org by the Stage-1 isolation layer — a job for org A
can never read org B's issues, jobs, workspace, or credential. Execution is
delegated to an Executor (hosted now, runner later); the ENFORCER VERDICT and
the PR-open stay here on the control plane.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.credentials import provider_for_workspace
from app.enforcer import enforce, is_protected
from app.executor import FixJob, executor_for
from app.executor.base import AgentStrategy
from app.models import Issue, Job, Workspace
from app.pr import GitHubPROpener, PROpener


def _now() -> datetime:
    return datetime.now(timezone.utc)


def remote_url_for(repo_slug: str) -> str:
    """Clone URL for a repo slug. A URL/path passes through (local dogfood/tests);
    an "owner/name" slug becomes a github.com https URL."""
    if "://" in repo_slug or repo_slug.startswith("/"):
        return repo_slug
    return f"https://github.com/{repo_slug}"


# --------------------------------------------------------------------- scan

def scan_issue(db: Session, ws: Workspace, number: int, title: str,
               predicted_paths: list[str]) -> Issue:
    """Upsert one scanned issue for a workspace (org-scoped). In production the
    scanner reads GitHub; here the caller supplies the fields."""
    issue = db.execute(
        select(Issue).where(Issue.workspace_id == ws.id, Issue.number == number)
    ).scalar_one_or_none()
    if issue is None:
        issue = Issue(org_id=ws.org_id, workspace_id=ws.id, number=number, title=title,
                      repo_slug=ws.repo_slug or "", predicted_paths=predicted_paths)
        db.add(issue)
    else:
        issue.title = title
        issue.predicted_paths = predicted_paths
    db.flush()
    return issue


# ------------------------------------------------------------------ classify

def classify_issue(issue: Issue) -> str:
    """Minimal gate/route: escalate to a human only if a predicted path is
    protected; otherwise route to the fleet (no prediction -> the agent explores
    the full checkout). The full LLM classifier is the engine's; this is the
    deciding stub the hosted executor consumes."""
    paths = issue.predicted_paths or []
    if any(is_protected(p, settings.protected_paths) for p in paths):
        route = "escalate"
    else:
        route = "fleet"
    issue.route = route
    return route


# ------------------------------------------------------------------- job run

def create_job(db: Session, ws: Workspace, issue: Issue) -> Job:
    job = Job(org_id=ws.org_id, workspace_id=ws.id, issue_id=issue.id,
              execution_mode=ws.execution_mode, status="pending")
    db.add(job)
    db.flush()
    return job


def run_fix_job(db: Session, job: Job, agent: AgentStrategy,
                opener: PROpener | None = None,
                test_command: list[str] | None = None) -> Job:
    """Execute a fix job end-to-end. `db` MUST be the org-scoped session."""
    opener = opener or GitHubPROpener()
    issue = db.get(Issue, job.issue_id)
    ws = db.get(Workspace, job.workspace_id)
    if issue is None or ws is None:                 # cross-org / missing -> refuse
        raise ValueError("job's issue/workspace not visible in this org context")

    job.status = "running"
    job.started_at = _now()
    db.commit()

    provider = provider_for_workspace(db, ws)

    def get_token() -> str | None:
        return provider.get_token() if provider else None

    fleet_config = ws.assigned_fleet.config if ws.assigned_fleet else {}
    fixjob = FixJob(
        org_id=job.org_id, workspace_id=ws.id, job_id=job.id,
        repo_slug=ws.repo_slug or "", remote_url=remote_url_for(ws.repo_slug or ""),
        base_branch=ws.base_branch, issue_number=issue.number, issue_title=issue.title,
        predicted_paths=list(issue.predicted_paths or []),
        test_command=test_command or list(fleet_config.get("test_command")
                                          or settings.default_test_command),
        fleet_config=fleet_config, get_token=get_token,
    )

    # EXECUTION (ephemeral, isolated — hosted now, runner later).
    executor = executor_for(ws.execution_mode, agent)
    result = executor.run(fixjob)

    # Record METADATA ONLY (never the diff/client code).
    job.outcome = result.outcome
    job.tests_passed = result.tests_passed
    job.files_changed = result.files_changed
    job.lines_added = result.lines_added
    job.lines_removed = result.lines_removed
    job.tokens = result.tokens
    job.cost = result.cost
    # Surface WHY it failed (last lines of the build/test output) so a failed job
    # is diagnosable in the UI, not just "tests did not pass".
    job.error = result.error
    if result.outcome == "test_failed" and result.test_output:
        job.error = result.test_output[-800:]

    # ENFORCER VERDICT — control plane, over the ACTUAL returned diff.
    verdict = enforce(result)
    if not verdict.authorized:
        # Protected-path veto on a fix -> 'vetoed'; everything else -> 'failed'.
        if result.outcome == "fixed":
            job.status = "vetoed"
            job.outcome = "vetoed"
        else:
            job.status = "failed"
        job.veto_reason = verdict.reason
    else:
        # Authorized -> open the PR. If the fix couldn't be verified (the base
        # branch already failed its build/tests), open it UNVERIFIED and flag it
        # for careful human review — the fleet still never merges.
        unverified = result.tests_passed is not True
        note = ("Opened UNVERIFIED: the build/tests were already failing on the "
                "base branch, so this fix could not be verified. Review carefully."
                if unverified else "")
        job.pr_url = opener.open(fixjob, result.diff, result.files_changed,
                                 get_token(), note=note)
        job.status = "pr_opened"
        if unverified:
            job.veto_reason = "unverified — base branch build/tests already failing"

    job.finished_at = _now()
    db.commit()
    return job
