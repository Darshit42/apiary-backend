"""Stage 3 acceptance bar: per-org hosted execution is isolated, ephemeral, and
credential-safe; the enforcer verdict is on the control plane; the executor seam
is pluggable. Runs against real local git 'dogfood' repos (file:// remotes).
"""
from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete

from app import crypto
from app.db import SessionLocal
from app.executor import HostedExecutor, RunnerExecutor, executor_for
from app.executor.base import ExecutionResult, FixJob
from app.executor.checkout import sparse_checkout, working_tree_files
from app.executor.ephemeral import ephemeral_workspace
from app.enforcer import enforce, is_protected
from app.jobs_service import classify_issue, create_job, run_fix_job, scan_issue
from app.models import Credential, Job, Org, Workspace
from app.tenancy import bind_org, unscoped_session
from tests.dogfood import (
    TEST_COMMAND,
    BadFixAgent,
    BreakAgent,
    CrashAgent,
    FixAgent,
    ProtectedPathAgent,
    SpyAgent,
    make_dogfood,
)


@pytest.fixture()
def factory(tmp_path_factory):
    """Create org+workspace(+credential) pointing at a fresh dogfood repo; clean
    up all created orgs (cascades to workspaces/issues/jobs/credentials)."""
    org_ids: list[uuid.UUID] = []

    def _make(secret: str = "SECRET", token: str | None = None, healthy: bool = False):
        repo = make_dogfood(Path(tempfile.mkdtemp()), secret=secret, healthy=healthy)
        with unscoped_session() as db:
            org = Org(name="O", slug=f"o-{uuid.uuid4().hex[:10]}")
            db.add(org)
            db.flush()
            ws = Workspace(org_id=org.id, name="main", slug="main",
                           repo_slug=repo.as_uri(), base_branch="main",
                           execution_mode="hosted")
            db.add(ws)
            db.flush()
            if token is not None:
                cred = Credential(org_id=org.id, workspace_id=ws.id, provider_type="pat",
                                  ciphertext=crypto.encrypt(token), last4=token[-4:])
                db.add(cred)
                db.flush()
                ws.credential_id = cred.id
            db.commit()
            org_ids.append(org.id)
            return org.id, ws.id, repo

    yield _make
    with unscoped_session() as db:
        db.execute(delete(Org).where(Org.id.in_(org_ids)))
        db.commit()


def _run(org_id, ws_id, agent, **kw):
    db = bind_org(SessionLocal(), org_id)
    try:
        ws = db.get(Workspace, ws_id)
        issue = scan_issue(db, ws, 1, "add() wrong", ["calc.py", "test_calc.py"])
        db.commit()
        classify_issue(issue)
        db.commit()
        job = create_job(db, ws, issue)
        db.commit()
        job = run_fix_job(db, job, agent, test_command=TEST_COMMAND, **kw)
        db.refresh(job)
        return job.id, job.status, job.outcome, job.tests_passed, job.pr_url, job.veto_reason
    finally:
        db.close()


def _no_leftovers() -> int:
    return len(list(Path(tempfile.gettempdir()).glob("apiary-org-*")))


# ------------------------------------------------------------- end-to-end

def test_hosted_job_scan_classify_execute_enforce_pr(factory):
    org_id, ws_id, repo = factory()
    _jid, status, outcome, tests, pr_url, _veto = _run(org_id, ws_id, FixAgent())
    assert status == "pr_opened"
    assert outcome == "fixed" and tests is True
    assert pr_url is not None and pr_url.startswith("branch:apiary/issue-1")
    assert _no_leftovers() == 0


# ------------------------------------------------------- two-org isolation

def test_two_org_jobs_are_totally_isolated(factory):
    a_org, a_ws, _ = factory(secret="AAA-secret", token="token-AAA-1111")
    b_org, b_ws, _ = factory(secret="BBB-secret", token="token-BBB-2222")
    spy_a, spy_b = SpyAgent(), SpyAgent()
    a_jid, *_ = _run(a_org, a_ws, spy_a)
    b_jid, *_ = _run(b_org, b_ws, spy_b)

    # Each job saw ONLY its own org's code and its own org's credential.
    assert spy_a.marker == "AAA-secret" and spy_a.token == "token-AAA-1111"
    assert spy_b.marker == "BBB-secret" and spy_b.token == "token-BBB-2222"
    assert spy_a.marker != spy_b.marker and spy_a.token != spy_b.token

    # Separate workspaces, each bound to its own org id, both destroyed.
    assert spy_a.checkout != spy_b.checkout
    assert str(a_org) in str(spy_a.checkout) and str(b_org) in str(spy_b.checkout)
    assert str(b_org) not in str(spy_a.checkout)
    assert not spy_a.checkout.exists() and not spy_b.checkout.exists()

    # Engine state is org-scoped: A's job is invisible to a B-bound session.
    db = bind_org(SessionLocal(), b_org)
    try:
        assert db.get(Job, a_jid) is None
    finally:
        db.close()


def test_org_cannot_run_a_job_it_cannot_see(factory):
    a_org, a_ws, _ = factory()
    b_org, b_ws, _ = factory()
    # Make a job in A, then try to run it while bound to B -> refused (not visible).
    db = bind_org(SessionLocal(), a_org)
    ws = db.get(Workspace, a_ws)
    issue = scan_issue(db, ws, 7, "x", ["calc.py"])
    db.commit()
    job = create_job(db, ws, issue)
    db.commit()
    a_job_id = job.id
    db.close()
    dbb = bind_org(SessionLocal(), b_org)
    try:
        assert dbb.get(Job, a_job_id) is None      # cross-org invisible
    finally:
        dbb.close()


# --------------------------------------------------------- ephemerality

def test_teardown_on_success(factory):
    org_id, ws_id, _ = factory()
    _run(org_id, ws_id, FixAgent())
    assert _no_leftovers() == 0


def test_teardown_on_test_failure(factory):
    # Dogfood's test fails on the base branch (the bug), so a fix that also fails
    # is NOT a regression — it opens UNVERIFIED (baseline-aware gating). Either
    # way the sandbox is destroyed, which is what this asserts.
    org_id, ws_id, _ = factory()
    _run(org_id, ws_id, BadFixAgent())
    assert _no_leftovers() == 0


def test_teardown_on_agent_crash(factory):
    org_id, ws_id, _ = factory()
    crash = CrashAgent()
    _jid, status, outcome, *_ = _run(org_id, ws_id, crash)
    assert outcome == "error"
    assert crash.checkout is not None
    assert not crash.checkout.parent.exists()      # the ephemeral dir is gone
    assert _no_leftovers() == 0


def test_regression_is_blocked(factory):
    # Healthy repo (test passes on base). A fix that BREAKS it is a regression ->
    # never opened.
    org_id, ws_id, _ = factory(healthy=True)
    _jid, status, outcome, tests, pr, veto = _run(org_id, ws_id, BreakAgent())
    assert status == "failed"
    assert outcome == "test_failed"
    assert pr is None
    assert "regress" in (veto or "")


def test_unverified_pr_when_base_branch_already_broken(factory):
    # Base branch's test already fails (the bug). A change that doesn't fix it is
    # not a regression -> opens an UNVERIFIED PR (flagged) rather than blocking,
    # so the fleet stays autonomous and a human reviews.
    org_id, ws_id, _ = factory()
    _jid, status, outcome, tests, pr, veto = _run(org_id, ws_id, BadFixAgent())
    assert status == "pr_opened"
    assert tests is False                 # the gate didn't pass...
    assert pr is not None                 # ...but it opened anyway (baseline broken)
    assert "unverified" in (veto or "").lower()


def test_ephemeral_context_shreds_on_exception():
    captured = {}
    with pytest.raises(RuntimeError):
        with ephemeral_workspace(uuid.uuid4(), uuid.uuid4()) as ws:
            captured["ws"] = ws
            (ws / "leak.txt").write_text("client code")
            raise RuntimeError("crash mid-job")
    assert not captured["ws"].exists()             # destroyed despite the crash


# --------------------------------------------------------- credential safety

def test_token_never_written_to_workspace_disk():
    tmp = Path(tempfile.mkdtemp())
    repo = make_dogfood(tmp, secret="s")
    token = "ghp_FAKE_SUPER_SECRET_TOKEN_9999"
    with ephemeral_workspace(uuid.uuid4(), uuid.uuid4()) as ws:
        co = ws / "repo"
        sparse_checkout(co, repo.as_uri(), "main", ["calc.py"], token)
        # The token must appear in NO file anywhere under the workspace...
        for p in ws.rglob("*"):
            if p.is_file():
                assert token not in p.read_bytes().decode("latin-1")
        # ...and specifically not in .git/config.
        assert token not in (co / ".git" / "config").read_text()


# ----------------------------------------------------------- sparse slice

def test_sparse_checkout_slices_large_repo():
    tmp = Path(tempfile.mkdtemp())
    repo = make_dogfood(tmp, secret="s")   # has vendor/big.bin (300 KB, unrelated)
    with ephemeral_workspace(uuid.uuid4(), uuid.uuid4()) as ws:
        co = ws / "repo"
        sparse_checkout(co, repo.as_uri(), "main", ["calc.py", "test_calc.py"], None)
        files = working_tree_files(co)
        assert "vendor/big.bin" not in files       # unrelated subdir sliced out
        assert "calc.py" in files                  # requested slice present
        assert not (co / "vendor" / "big.bin").exists()


# ------------------------------------------------------------- the seam

def test_executor_seam_pluggable():
    hosted = executor_for("hosted", FixAgent())
    runner = executor_for("runner", FixAgent())
    assert isinstance(hosted, HostedExecutor) and hosted.mode == "hosted"
    assert isinstance(runner, RunnerExecutor) and runner.mode == "runner"
    # Both satisfy the Executor protocol (have .run); the runner is a defined stub.
    assert hasattr(hosted, "run") and hasattr(runner, "run")
    job = FixJob(org_id=uuid.uuid4(), workspace_id=uuid.uuid4(), job_id=uuid.uuid4(),
                 repo_slug="x/y", remote_url="file:///x", base_branch="main",
                 issue_number=1, issue_title="t", predicted_paths=[], test_command=[],
                 fleet_config={}, get_token=lambda: None)
    with pytest.raises(NotImplementedError):
        runner.run(job)


def test_unknown_execution_mode_rejected():
    with pytest.raises(ValueError, match="execution_mode"):
        executor_for("mystery", FixAgent())


# --------------------------------------------------------- enforcer verdict

def test_enforcer_vetoes_protected_path(factory):
    org_id, ws_id, repo = factory()
    _jid, status, outcome, tests, pr, veto = _run(org_id, ws_id, ProtectedPathAgent())
    assert status == "vetoed"
    assert "protected" in (veto or "")
    assert pr is None
    # No branch was pushed to the remote (the PR-open never ran).
    import subprocess
    br = subprocess.run(["git", "branch", "--list", "apiary/*"], cwd=str(repo),
                        capture_output=True, text=True).stdout.strip()
    assert br == ""


def test_enforcer_unit_rules():
    ok = ExecutionResult(outcome="fixed", files_changed=["src/a.py"], tests_passed=True)
    assert enforce(ok).authorized
    assert not enforce(ExecutionResult(outcome="fixed", files_changed=[".github/x.yml"],
                                       tests_passed=True)).authorized
    # a regression (fix broke a passing gate) is labelled test_failed -> blocked
    assert not enforce(ExecutionResult(outcome="test_failed", files_changed=["a.py"],
                                       tests_passed=False)).authorized
    # an unverified fix (gate never passed at baseline) is 'fixed' -> allowed
    assert enforce(ExecutionResult(outcome="fixed", files_changed=["a.py"],
                                   tests_passed=False, baseline_passed=False)).authorized
    assert not enforce(ExecutionResult(outcome="no_fix")).authorized
    assert not enforce(ExecutionResult(outcome="error", error="x")).authorized
    assert is_protected(".github/workflows/ci.yml", (".github/",))
    assert is_protected("deploy/key.pem", ("*.pem",))
    assert not is_protected("src/app.py", (".github/", "*.pem"))
