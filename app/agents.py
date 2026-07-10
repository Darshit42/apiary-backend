"""Agent strategies — the fix-making step behind the Stage-3 executor seam.

ClaudeCodeAgent is the real one: it runs the `claude` CLI headlessly inside the
ephemeral, isolated per-job checkout to make the fix. Because the checkout is a
throwaway per-job sandbox, `--dangerously-skip-permissions` is appropriate — the
agent can only touch that one directory, which the enforcer then vets before any
PR is opened.
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.config import settings
from app.executor.base import AgentOutcome, FixJob


def predict_paths(title: str, body: str) -> list[str]:
    """Best-effort file predictions from an issue's text (drives the sparse
    slice). Empty -> the executor does a full checkout and the agent explores."""
    text = f"{title}\n{body}"
    hits = re.findall(r"[\w./-]+\.[A-Za-z]{1,5}", text)
    seen: list[str] = []
    for h in hits:
        h = h.strip("`'\"()[],")
        if "/" in h or h.count(".") == 1:
            if h not in seen and not h.startswith("http"):
                seen.append(h)
    return seen[:8]


def _work_order(job: FixJob) -> str:
    return (
        f"You are an autonomous fix agent working in an isolated checkout of "
        f"{job.repo_slug}. Fix this issue with the MINIMAL change:\n\n"
        f"Issue #{job.issue_number}: {job.issue_title}\n\n"
        "Rules:\n"
        "- Edit only what's needed to resolve the issue.\n"
        "- Do NOT commit, push, or open a PR — that is handled for you.\n"
        "- Do NOT touch CI/workflow, infra, or secret files.\n"
        "- If you cannot make a confident fix, make no changes.\n"
    )


@dataclass
class ClaudeCodeAgent:
    """Runs `claude` headless in the checkout. Requires the claude CLI on PATH."""

    claude_bin: str = "claude"
    mode: str = "claude"

    def apply_fix(self, checkout: Path, job: FixJob) -> AgentOutcome:
        try:
            proc = subprocess.run(
                [self.claude_bin, "-p", _work_order(job),
                 "--dangerously-skip-permissions", "--output-format", "json"],
                cwd=str(checkout), capture_output=True, text=True,
                timeout=settings.job_timeout_seconds,
            )
        except FileNotFoundError as exc:
            raise RuntimeError("claude CLI not found on PATH") from exc
        except subprocess.TimeoutExpired:
            return AgentOutcome(made_changes=self._dirty(checkout), note="agent timed out")

        tokens, cost = self._usage(proc.stdout)
        return AgentOutcome(made_changes=self._dirty(checkout), tokens=tokens, cost=cost,
                            note=(proc.stderr or "")[-300:])

    @staticmethod
    def _dirty(checkout: Path) -> bool:
        out = subprocess.run(["git", "status", "--porcelain"], cwd=str(checkout),
                             capture_output=True, text=True).stdout.strip()
        return bool(out)

    @staticmethod
    def _usage(stdout: str) -> tuple[int, float]:
        try:
            doc = json.loads(stdout)
            usage = doc.get("usage") or {}
            tokens = int(usage.get("input_tokens", 0)) + int(usage.get("output_tokens", 0))
            return tokens, float(doc.get("total_cost_usd", 0.0) or 0.0)
        except (ValueError, TypeError, AttributeError):
            return 0, 0.0
