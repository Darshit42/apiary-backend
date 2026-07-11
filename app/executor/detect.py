"""Auto-detect how to verify a fix — pick the gate that matches the repo's stack,
instead of assuming pytest. Runs inside the ephemeral checkout so it reflects the
actual project.

The plan is split into `setup` (install deps — run ONCE) and `verify` (the gate:
build/test — run for the baseline AND after the fix, so the executor can tell a
fix that BREAKS a working build from one that merely fails to fix an
already-broken repo). Node -> install + build/test; Python -> pytest; Go -> go
test; Rust -> cargo test. None when unrecognized.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

_NODE_DIRS = ("", "frontend", "web", "client", "app", "ui", "site")
_PY_DIRS = ("", "backend", "server", "api", "src")


@dataclass
class TestPlan:
    workdir: Path
    setup: list[list[str]]                       # install deps (run once)
    verify: list[list[str]]                      # the gate (run baseline + fix)
    env: dict[str, str] = field(default_factory=dict)
    label: str = ""


def _scripts(pkg: Path) -> dict:
    try:
        return json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}
    except (ValueError, OSError):
        return {}


def _npm_install(d: Path) -> list[str]:
    if (d / "package-lock.json").is_file():
        return ["npm", "ci", "--no-audit", "--no-fund"]
    return ["npm", "install", "--no-audit", "--no-fund"]


def detect_test_plan(checkout: Path) -> TestPlan | None:
    for sub in _NODE_DIRS:
        d = checkout / sub if sub else checkout
        if (d / "package.json").is_file():
            scripts = _scripts(d / "package.json")
            if "build" in scripts:
                verify = [["npm", "run", "build"]]        # compiles = strong gate
            elif "test" in scripts:
                verify = [["npm", "run", "test"]]
            else:
                verify = []                                # install-only (weak) gate
            # CI=true stops react-scripts/vitest from watching (which would hang).
            return TestPlan(workdir=d, setup=[_npm_install(d)], verify=verify,
                            env={"CI": "true"}, label="node")

    for sub in _PY_DIRS:
        d = checkout / sub if sub else checkout
        if (d / "pyproject.toml").is_file() or (d / "setup.py").is_file() \
                or (d / "requirements.txt").is_file() or (d / "conftest.py").is_file():
            return TestPlan(workdir=d, setup=[], verify=[["python", "-m", "pytest", "-q"]],
                            label="python")
        if (d / "go.mod").is_file():
            return TestPlan(workdir=d, setup=[], verify=[["go", "test", "./..."]], label="go")
        if (d / "Cargo.toml").is_file():
            return TestPlan(workdir=d, setup=[], verify=[["cargo", "test", "--quiet"]],
                            label="rust")

    return None
