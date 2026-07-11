"""HostedExecutor — runs a fix on OUR infra in an ephemeral, per-org-isolated
workspace, then destroys it. Returns the diff + test results to the control
plane (which makes the enforcer verdict); it never decides, never opens the PR.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import os
import shutil

from app.config import settings
from app.executor.base import AgentStrategy, ExecutionResult, FixJob
from app.executor.checkout import diff_and_stat, sparse_checkout
from app.executor.detect import detect_test_plan
from app.executor.ephemeral import ephemeral_workspace


def _resolve(step: list[str]) -> list[str]:
    """Make a command runnable across platforms. On Windows, `npm`/`yarn`/etc.
    resolve to `.cmd`/`.bat` shims that CreateProcess can't run directly — launch
    those via `cmd /c`. Elsewhere, resolve the executable on PATH.
    """
    exe = shutil.which(step[0]) or step[0]
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", exe, *step[1:]]
    return [exe, *step[1:]]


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

                # Resolve the gate: detected plan, else the job's explicit command.
                plan = detect_test_plan(checkout)
                if plan is not None:
                    workdir, setup, verify, gate_env = (
                        plan.workdir, plan.setup, plan.verify, plan.env)
                elif job.test_command:
                    workdir, setup, verify, gate_env = checkout, [], [job.test_command], {}
                else:
                    workdir, setup, verify, gate_env = checkout, [], [], {}

                setup_ok = True
                if setup:
                    setup_ok, _ = self._run(workdir, setup, gate_env)

                # Verify the BASE branch FIRST (before the agent), so if it's
                # already broken we can hand the agent the error and it fixes that
                # too — the whole point of the fleet: produce a mergeable PR.
                baseline_passed = None
                build_error: str | None = None
                if verify and setup_ok:
                    baseline_passed, base_out = self._run(workdir, verify, gate_env)
                    if baseline_passed is False:
                        build_error = base_out

                outcome_agent = self.agent.apply_fix(checkout, job, build_error=build_error)
                if not outcome_agent.made_changes:
                    return ExecutionResult(
                        outcome="no_fix", tokens=outcome_agent.tokens,
                        cost=outcome_agent.cost, test_output=outcome_agent.note,
                    )

                diff, changed, added, removed = diff_and_stat(checkout)

                # Verify the FIX (agent may have fixed the issue AND the base break).
                if not verify or not setup_ok:
                    fix_passed, out = True, ("(unverified: no gate)" if not verify
                                            else "(unverified: dependency install failed)")
                else:
                    fix_passed, out = self._run(workdir, verify, gate_env)
                    if not fix_passed and build_error:
                        out = f"[fix still failing]\n{out}\n\n[base branch was already broken]"

                regressed = (fix_passed is False and baseline_passed is True)
                result = ExecutionResult(
                    outcome="test_failed" if regressed else "fixed",
                    diff=diff, files_changed=changed,
                    lines_added=added, lines_removed=removed,
                    tests_passed=fix_passed, baseline_passed=baseline_passed,
                    test_output=out[-4000:],
                    tokens=outcome_agent.tokens, cost=outcome_agent.cost,
                )
                return result
            except Exception as exc:  # noqa: BLE001 — turn any failure into a result
                return ExecutionResult(outcome="error", error=str(exc)[:900])
            finally:
                token = None                          # ensure the token ref is gone
                del token
        # workspace (and every byte of client code) is now destroyed.

    def _run(self, workdir: Path, steps: list[list[str]],
             extra_env: dict[str, str]) -> tuple[bool, str]:
        env = {**os.environ, **extra_env}
        chunks: list[str] = []
        for step in steps:
            try:
                proc = subprocess.run(
                    _resolve(step), cwd=str(workdir), env=env, capture_output=True,
                    text=True, timeout=settings.job_timeout_seconds,
                )
            except FileNotFoundError:
                return False, f"command not found: {step[0]}"
            except subprocess.TimeoutExpired:
                return False, f"step timed out: {' '.join(step)}"
            chunks.append(f"$ {' '.join(step)}\n{(proc.stdout + proc.stderr)[-1500:]}")
            if proc.returncode != 0:
                return False, "\n".join(chunks)[-4000:]
        return True, "\n".join(chunks)[-4000:]
