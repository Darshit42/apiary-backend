"""Executor seam types: FixJob (input), ExecutionResult (output), the Executor
protocol, and the AgentStrategy seam (where the real Claude agent plugs in).
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class FixJob:
    """Everything an executor needs to run one fix, and nothing more.

    `get_token` is the credential seam (Stage 4a): the executor calls it to
    obtain the org's GitHub token IN MEMORY at checkout time and never stores
    it. It is a callable, not a value, so the plaintext isn't sitting in the
    job object longer than needed.
    """

    org_id: uuid.UUID
    workspace_id: uuid.UUID
    job_id: uuid.UUID
    repo_slug: str                       # "owner/name"
    remote_url: str                      # clone URL (https for GitHub, file:// in tests)
    base_branch: str
    issue_number: int
    issue_title: str
    predicted_paths: list[str]           # sparse-checkout slice
    test_command: list[str]              # e.g. ["python", "-m", "pytest", "-q"]
    fleet_config: dict
    get_token: Callable[[], str | None]


@dataclass
class AgentOutcome:
    """Result of the agent step: did it change files, and what did it cost."""

    made_changes: bool
    tokens: int = 0
    cost: float = 0.0
    note: str = ""


class AgentStrategy(Protocol):
    """The fix-making step. Production plugs in the Claude Code agent here (the
    engine's proven agent flow); tests/dogfood inject a deterministic strategy.
    Must ONLY mutate files inside `checkout_dir`.
    """

    def apply_fix(self, checkout_dir: Path, job: FixJob,
                  build_error: str | None = None) -> AgentOutcome:
        """`build_error` is the base branch's build/test failure output (if it was
        already broken) so the agent can fix that too, not just the issue."""
        ...


@dataclass
class ExecutionResult:
    """What the executor returns to the control plane. `diff` is held in memory
    only — the control plane enforces on it then discards it; it is never
    persisted (client code does not persist in the hosted model).
    """

    outcome: str                         # fixed | no_fix | test_failed | error
    diff: str = ""
    files_changed: list[str] = field(default_factory=list)
    lines_added: int = 0
    lines_removed: int = 0
    tests_passed: bool | None = None     # did the gate pass AFTER the fix?
    baseline_passed: bool | None = None  # did the gate pass on the UNCHANGED repo?
    test_output: str = ""
    tokens: int = 0
    cost: float = 0.0
    error: str | None = None


class Executor(Protocol):
    mode: str

    def run(self, job: FixJob) -> ExecutionResult:
        ...
