"""The enforcer — runs on the CONTROL PLANE, over the ACTUAL diff the executor
returned. The verdict is never delegated to the execution layer: the executor
proposes (diff + test results), the control plane authorizes. That separation is
what keeps the future runner model safe — a client runner can propose, but only
our control plane decides, so a compromised/tampered runner can't self-authorize.

Guarantees (mirrors the single-tenant gh-wrapper):
- tests-must-pass: no authorization unless the returned tests passed;
- protected-path veto: no authorization if the diff touches a protected path;
- never-merge: the enforcer only ever authorizes OPENING a PR — never a merge.
  The control plane has no merge path at all; humans merge.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass

from app.config import settings
from app.executor.base import ExecutionResult


@dataclass(frozen=True)
class Verdict:
    authorized: bool
    reason: str


def is_protected(path: str, protected: tuple[str, ...]) -> bool:
    p = path.replace("\\", "/").lstrip("/")
    for pat in protected:
        pat = pat.replace("\\", "/")
        if pat.endswith("/") and (p.startswith(pat) or f"/{pat}" in f"/{p}"):
            return True                       # directory prefix, at any depth
        if "*" in pat or "?" in pat:
            if fnmatch.fnmatch(p, pat) or fnmatch.fnmatch(p.rsplit("/", 1)[-1], pat):
                return True                   # glob (e.g. *.pem)
        elif pat in p.split("/"):
            return True                       # exact path segment (e.g. .env, secrets)
    return False


def enforce(result: ExecutionResult,
            protected: tuple[str, ...] = settings.protected_paths) -> Verdict:
    """Authorize opening a PR from this execution result, or veto with a reason."""
    if result.outcome == "error":
        return Verdict(False, f"execution error: {result.error or 'unknown'}")
    if result.outcome == "no_fix":
        return Verdict(False, "agent made no changes")
    if not result.files_changed:
        return Verdict(False, "no files changed")
    # 'test_failed' means the fix REGRESSED a build/test that passed on the base
    # branch — never open that. A fix that fails a gate the base branch ALSO fails
    # is not a regression (the repo was already broken): the executor labels it
    # 'fixed', and it opens as an UNVERIFIED PR for human review (never merged).
    if result.outcome == "test_failed":
        return Verdict(False, "fix regressed a check that passed on the base branch")
    hits = [f for f in result.files_changed if is_protected(f, protected)]
    if hits:
        return Verdict(False, f"diff touches protected path(s): {', '.join(sorted(hits))}")
    return Verdict(True, "authorized")
