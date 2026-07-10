"""Auto-detect how to verify a fix — pick the test/build gate that matches the
repo's stack, instead of assuming pytest. Runs after the agent's changes, inside
the ephemeral checkout, so it reflects the actual project.

Node -> install + build (or test); Python -> pytest; Go -> go test; Rust ->
cargo test. Returns None when nothing is recognized (the caller then falls back
to the job's explicit test_command, or treats it as unverified).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

# Where a manifest might live (monorepos often nest the app).
_NODE_DIRS = ("", "frontend", "web", "client", "app", "ui", "site")
_PY_DIRS = ("", "backend", "server", "api", "src")


@dataclass
class TestPlan:
    workdir: Path
    steps: list[list[str]]
    env: dict[str, str] = field(default_factory=dict)
    label: str = ""


def _scripts(pkg: Path) -> dict:
    try:
        return json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}
    except (ValueError, OSError):
        return {}


def _npm_install(d: Path) -> list[str]:
    # `npm ci` needs a lockfile; otherwise `npm install`.
    if (d / "package-lock.json").is_file():
        return ["npm", "ci", "--no-audit", "--no-fund"]
    return ["npm", "install", "--no-audit", "--no-fund"]


def detect_test_plan(checkout: Path) -> TestPlan | None:
    for sub in _NODE_DIRS:
        d = checkout / sub if sub else checkout
        if (d / "package.json").is_file():
            scripts = _scripts(d / "package.json")
            steps = [_npm_install(d)]
            if "build" in scripts:
                steps.append(["npm", "run", "build"])   # compiles = strong gate
            elif "test" in scripts:
                steps.append(["npm", "run", "test"])
            # CI=true stops react-scripts/vitest from watching (which would hang).
            return TestPlan(workdir=d, steps=steps, env={"CI": "true"}, label="node")

    for sub in _PY_DIRS:
        d = checkout / sub if sub else checkout
        if (d / "pyproject.toml").is_file() or (d / "setup.py").is_file() \
                or (d / "requirements.txt").is_file() or (d / "conftest.py").is_file():
            return TestPlan(workdir=d, steps=[["python", "-m", "pytest", "-q"]], label="python")
        if (d / "go.mod").is_file():
            return TestPlan(workdir=d, steps=[["go", "test", "./..."]], label="go")
        if (d / "Cargo.toml").is_file():
            return TestPlan(workdir=d, steps=[["cargo", "test", "--quiet"]], label="rust")

    return None
