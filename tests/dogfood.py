"""Local 'dogfood' git repo + agent strategies for Stage-3 execution tests.

make_dogfood builds a real git repo (buggy module + failing test + a per-repo
secret marker + an unrelated large subdir) so tests exercise real sparse
checkout / diff / push against a file:// remote — no network, no GitHub.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from app.executor.base import AgentOutcome, FixJob

TEST_COMMAND = [sys.executable, "-m", "pytest", "-q"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)


def make_dogfood(tmp: Path, secret: str = "SECRET-MARKER", healthy: bool = False) -> Path:
    """A repo whose test fails until add() is fixed (`healthy=True` -> the test
    passes on the base branch, for regression tests). `secret` is unique per repo
    so cross-org tests can prove a job only ever saw its own org's code."""
    repo = tmp / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "t@t.dev")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "receive.denyCurrentBranch", "ignore")  # allow branch pushes
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n" if healthy
                                  else "def add(a, b):\n    return a - b  # bug\n")
    (repo / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    (repo / ".gitignore").write_text("__pycache__/\n*.pyc\n")    # like every real repo
    (repo / "marker.txt").write_text(secret)                     # per-repo secret
    (repo / "vendor").mkdir()
    (repo / "vendor" / "big.bin").write_text("X" * 300_000)      # unrelated, must slice out
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


# ------------------------------------------------------------ agent strategies

class FixAgent:
    """Correctly fixes add() so the test passes."""

    def apply_fix(self, checkout: Path, job: FixJob, build_error=None) -> AgentOutcome:
        (checkout / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        return AgentOutcome(made_changes=True, tokens=900, cost=0.03)


class BadFixAgent:
    """Changes code but leaves the test failing."""

    def apply_fix(self, checkout: Path, job: FixJob, build_error=None) -> AgentOutcome:
        (checkout / "calc.py").write_text("def add(a, b):\n    return a * b\n")
        return AgentOutcome(made_changes=True, tokens=500, cost=0.01)


class ProtectedPathAgent:
    """Fixes the code but also touches a protected path (must be vetoed)."""

    def apply_fix(self, checkout: Path, job: FixJob, build_error=None) -> AgentOutcome:
        (checkout / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (checkout / ".github").mkdir(exist_ok=True)
        (checkout / ".github" / "workflows").mkdir(exist_ok=True)
        (checkout / ".github" / "workflows" / "evil.yml").write_text("on: push\n")
        return AgentOutcome(made_changes=True, tokens=700, cost=0.02)


class BreakAgent:
    """Introduces a regression: breaks add() on a healthy repo (test was passing)."""

    def apply_fix(self, checkout: Path, job: FixJob, build_error=None) -> AgentOutcome:
        (checkout / "calc.py").write_text("def add(a, b):\n    return a - b\n")
        return AgentOutcome(made_changes=True, tokens=200, cost=0.005)


class CrashAgent:
    """Records the workspace path, then raises — to prove teardown on crash."""

    def __init__(self) -> None:
        self.checkout: Path | None = None

    def apply_fix(self, checkout: Path, job: FixJob, build_error=None) -> AgentOutcome:
        self.checkout = checkout
        raise RuntimeError("boom inside the agent")


class SpyAgent:
    """Records what the job saw: its checkout path and the repo's secret marker,
    plus the token its get_token returned — so isolation can be asserted."""

    def __init__(self) -> None:
        self.checkout: Path | None = None
        self.marker: str | None = None
        self.token: str | None = None

    def apply_fix(self, checkout: Path, job: FixJob, build_error=None) -> AgentOutcome:
        self.checkout = checkout
        m = checkout / "marker.txt"
        self.marker = m.read_text() if m.exists() else None
        self.token = job.get_token()
        (checkout / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        return AgentOutcome(made_changes=True, tokens=100, cost=0.01)
