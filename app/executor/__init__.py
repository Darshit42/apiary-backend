"""Execution seam (Stage 3).

An Executor takes a FixJob and RUNS the fix — checkout, agent, tests — returning
a result. The control plane then makes the enforcer verdict on the returned diff
(execution and decision are deliberately separate; see app/enforcer.py).

Two implementations satisfy the same seam:
- HostedExecutor: runs on OUR infra in an ephemeral, per-org-isolated workspace.
- RunnerExecutor: dispatches to a client's self-hosted runner (STUB — the branch
  is defined so callers don't change when it lands).

`executor_for(mode, agent)` picks by workspace.execution_mode. Callers never know
which implementation ran — same pattern as the credential provider seam.
"""
from __future__ import annotations

from app.executor.base import (
    AgentOutcome,
    AgentStrategy,
    ExecutionResult,
    Executor,
    FixJob,
)
from app.executor.hosted import HostedExecutor
from app.executor.runner import RunnerExecutor

__all__ = [
    "AgentOutcome", "AgentStrategy", "ExecutionResult", "Executor", "FixJob",
    "HostedExecutor", "RunnerExecutor", "executor_for",
]


def executor_for(mode: str, agent: AgentStrategy) -> Executor:
    if mode == "hosted":
        return HostedExecutor(agent=agent)
    if mode == "runner":
        return RunnerExecutor()
    raise ValueError(f"unknown execution_mode: {mode!r}")
