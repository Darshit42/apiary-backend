"""RunnerExecutor — STUB for the self-hosted runner model (agents run in the
client's environment; our control plane dispatches and gates).

Defined so `execution_mode == 'runner'` is a real branch and callers don't change
when it ships. When built, `run()` dispatches the FixJob to the client's runner,
which does the checkout/agent/tests in THEIR environment and returns the same
ExecutionResult shape — the control plane's enforcer verdict is unchanged, which
is exactly what keeps the runner model safe (it proposes; we authorize).
"""
from __future__ import annotations

from dataclasses import dataclass

from app.executor.base import ExecutionResult, FixJob


@dataclass
class RunnerExecutor:
    mode: str = "runner"

    def run(self, job: FixJob) -> ExecutionResult:
        raise NotImplementedError(
            "runner execution mode is not built yet; ships with self-hosted runners"
        )
