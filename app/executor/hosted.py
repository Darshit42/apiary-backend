"""HostedExecutor — runs a fix on OUR infra in an ephemeral, per-org-isolated
workspace, then destroys it. Returns the diff + test results to the control
plane (which makes the enforcer verdict); it never decides, never opens the PR.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.config import settings
from app.executor.base import AgentStrategy, ExecutionResult, FixJob
from app.executor.checkout import diff_and_stat, sparse_checkout
from app.executor.ephemeral import ephemeral_workspace


@dataclass
class HostedExecutor:
    """Executor for execution_mode == 'hosted'."""

    agent: AgentStrategy
    mode: str = "hosted"

    def run(self, job: FixJob) -> ExecutionResult:
        # The whole run lives inside the ephemeral workspace; its context manager
        # guarantees teardown on success, failure, OR crash.
        with ephemeral_workspace(job.org_id, job.job_id) as workspace:
            checkout = workspace / "repo"
            token: str | None = None
            try:
                token = job.get_token()               # decrypt in memory, here only
                sparse_checkout(checkout, job.remote_url, job.base_branch,
                                job.predicted_paths, token)
                token = None                          # done with auth; drop the ref

                outcome_agent = self.agent.apply_fix(checkout, job)
                if not outcome_agent.made_changes:
                    return ExecutionResult(
                        outcome="no_fix", tokens=outcome_agent.tokens,
                        cost=outcome_agent.cost, test_output=outcome_agent.note,
                    )

                diff, changed, added, removed = diff_and_stat(checkout)
                passed, test_output = self._run_tests(checkout, job.test_command)
                return ExecutionResult(
                    outcome="fixed" if passed else "test_failed",
                    diff=diff, files_changed=changed,
                    lines_added=added, lines_removed=removed,
                    tests_passed=passed, test_output=test_output,
                    tokens=outcome_agent.tokens, cost=outcome_agent.cost,
                )
            except Exception as exc:  # noqa: BLE001 — turn any failure into a result
                return ExecutionResult(outcome="error", error=str(exc)[:900])
            finally:
                token = None                          # ensure the token ref is gone
                del token
        # workspace (and every byte of client code) is now destroyed.

    def _run_tests(self, checkout: Path, command: list[str]) -> tuple[bool, str]:
        if not command:
            return True, "(no test command configured)"
        try:
            proc = subprocess.run(
                command, cwd=str(checkout), capture_output=True, text=True,
                timeout=settings.job_timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return False, "tests timed out"
        out = (proc.stdout + proc.stderr)[-4000:]
        return proc.returncode == 0, out
