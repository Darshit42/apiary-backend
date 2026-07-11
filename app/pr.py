"""Opening the PR — a control-plane action that runs ONLY after the enforcer
authorizes. Behind a seam so the hosted flow and a future runner flow share it.

The opener applies the (already-authorized) diff in a FRESH ephemeral, per-job
workspace — sparse checkout of just the changed paths, `git apply`, commit on a
new branch, push, open the PR — then the workspace is destroyed. The token is
held in memory only (from the credential seam) and injected to git via env, never
written to disk. For non-GitHub remotes (the local dogfood/tests) there is no PR
API, so we push the branch and return a branch ref as the "pr_url".
"""
from __future__ import annotations

import json
import subprocess
import urllib.request
from pathlib import Path
from typing import Protocol

from app.config import settings
from app.executor.base import FixJob
from app.executor.checkout import _auth_env, sparse_checkout
from app.executor.ephemeral import ephemeral_workspace


class PROpener(Protocol):
    def open(self, job: FixJob, diff: str, files_changed: list[str],
             token: str | None, note: str = "") -> str:
        ...


class GitHubPROpener:
    """Apply the authorized diff, push a branch, open a PR (GitHub) or return a
    branch ref (local remotes)."""

    def open(self, job: FixJob, diff: str, files_changed: list[str],
             token: str | None, note: str = "") -> str:
        self._note = note
        # Unique per run so a re-run never collides with an existing branch/PR
        # (a fixed name gets a non-fast-forward rejection the second time).
        branch = f"apiary/issue-{job.issue_number}-{str(job.job_id)[:8]}"
        # Slice the changed paths (plus predicted) so `git apply` has its targets.
        slice_paths = sorted(set(files_changed) | set(job.predicted_paths))
        with ephemeral_workspace(job.org_id, job.job_id) as ws:
            co = ws / "pr"
            sparse_checkout(co, job.remote_url, job.base_branch, slice_paths, token)
            # write_bytes (not write_text) so Windows doesn't rewrite \n -> \r\n
            # and corrupt the patch — git apply is byte-exact.
            (ws / "patch.diff").write_bytes(diff.encode("utf-8"))
            self._git(co, ["checkout", "-b", branch], token=None)
            self._git(co, ["apply", "--whitespace=nowarn", str(ws / "patch.diff")], token=None)
            self._git(co, ["add", "-A"], token=None)
            self._git(co, ["commit", "-m", f"Apiary fix for #{job.issue_number}: {job.issue_title}"],
                      token=None)
            self._git(co, ["push", "-u", "origin", branch], token=token)
            return self._open_pr(job, branch, token)

    def _git(self, cwd: Path, args: list[str], token: str | None) -> None:
        import os
        proc = subprocess.run(["git", *args], cwd=str(cwd),
                              env={**os.environ, **_auth_env(token)},
                              capture_output=True, text=True,
                              timeout=settings.git_timeout_seconds)
        if proc.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {proc.stderr.strip()[:300]}")

    def _open_pr(self, job: FixJob, branch: str, token: str | None) -> str:
        # Local/file remotes have no PR API — the pushed branch IS the result.
        if not job.remote_url.startswith("http") or "github.com" not in job.remote_url:
            return f"branch:{branch}"
        api = f"{settings.github_api_url.rstrip('/')}/repos/{job.repo_slug}/pulls"
        extra = f"\n\n> ⚠️ {self._note}" if getattr(self, "_note", "") else ""
        body = json.dumps({
            "title": f"Apiary fix for #{job.issue_number}: {job.issue_title}",
            "head": branch, "base": job.base_branch,
            "body": f"Automated fix for issue #{job.issue_number}. Review required — "
                    f"Apiary never merges.{extra}",
        }).encode()
        req = urllib.request.Request(api, data=body, method="POST", headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        })
        with urllib.request.urlopen(req, timeout=settings.github_timeout_seconds) as resp:
            return json.loads(resp.read()).get("html_url", f"branch:{branch}")
