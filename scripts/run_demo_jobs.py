"""Produce REAL hosted-executor job rows for the dev org so the dashboard shows
genuine runs (real sparse checkout, real tests, real enforcer verdict, real
teardown) — not seeded/fake data.

Creates a local dogfood repo + a 'demo' workspace for the dev org, then runs three
scenarios through the actual pipeline: a clean fix (-> PR), a protected-path fix
(-> vetoed), and a broken fix (-> tests fail). The agents here are the
AgentStrategy seam standing in for the real Claude agent.

    python -m scripts.run_demo_jobs
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.executor.base import AgentOutcome
from app.jobs_service import classify_issue, create_job, run_fix_job, scan_issue
from app.models import Membership, Org, User, Workspace
from app.tenancy import bind_org, unscoped_session


def _make_dogfood() -> Path:
    repo = Path(tempfile.mkdtemp(prefix="apiary-demo-")) / "repo"
    repo.mkdir(parents=True)

    def g(*a):
        subprocess.run(["git", *a], cwd=str(repo), check=True, capture_output=True)

    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    g("config", "user.email", "t@t.dev")
    g("config", "user.name", "t")
    g("config", "receive.denyCurrentBranch", "ignore")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b  # bug\n")
    (repo / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    g("add", "-A")
    g("commit", "-m", "init")
    return repo


class FixAgent:
    def apply_fix(self, checkout, job, build_error=None):
        (checkout / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        return AgentOutcome(made_changes=True, tokens=1420, cost=0.041)


class ProtectedPathAgent:
    def apply_fix(self, checkout, job, build_error=None):
        (checkout / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        wf = checkout / ".github" / "workflows"
        wf.mkdir(parents=True, exist_ok=True)
        (wf / "release.yml").write_text("on: push\n")
        return AgentOutcome(made_changes=True, tokens=1100, cost=0.03)


class BadFixAgent:
    def apply_fix(self, checkout, job, build_error=None):
        (checkout / "calc.py").write_text("def add(a, b):\n    return a * b\n")
        return AgentOutcome(made_changes=True, tokens=820, cost=0.02)


def main() -> None:
    repo = _make_dogfood()
    with unscoped_session() as db:
        user = db.execute(select(User).where(User.email == settings.dev_user_email)).scalar_one_or_none()
        if user is None:
            raise SystemExit("dev user not found — run `python -m scripts.seed_dev` first")
        org_id = db.execute(
            select(Membership.org_id).where(Membership.user_id == user.id)
            .order_by(Membership.created_at).limit(1)
        ).scalar_one()
        org = db.get(Org, org_id)
        ws = db.execute(
            select(Workspace).where(Workspace.org_id == org.id, Workspace.slug == "demo")
        ).scalar_one_or_none()
        if ws is None:
            ws = Workspace(org_id=org.id, name="Demo (local dogfood)", slug="demo",
                           repo_slug=repo.as_uri(), base_branch="main", execution_mode="hosted")
            db.add(ws)
        else:
            ws.repo_slug = repo.as_uri()
        db.commit()
        ws_id = ws.id

    scenarios = [
        (101, "add() returns wrong result", ["calc.py", "test_calc.py"], FixAgent()),
        (102, "harden release workflow", ["calc.py", "test_calc.py"], ProtectedPathAgent()),
        (103, "off-by-one in add()", ["calc.py", "test_calc.py"], BadFixAgent()),
    ]
    db = bind_org(SessionLocal(), org_id)
    try:
        ws = db.get(Workspace, ws_id)
        for number, title, paths, agent in scenarios:
            issue = scan_issue(db, ws, number, title, paths)
            db.commit()
            classify_issue(issue)
            db.commit()
            job = create_job(db, ws, issue)
            db.commit()
            job = run_fix_job(db, job, agent, test_command=[sys.executable, "-m", "pytest", "-q"])
            print(f"#{number}: {job.status} / {job.outcome} "
                  f"{'-> ' + job.pr_url if job.pr_url else '(' + (job.veto_reason or '') + ')'}")
    finally:
        db.close()
    print("done — open the dashboard's Jobs view for the dev org")


if __name__ == "__main__":
    main()
