"""Test-command auto-detection picks the gate that matches the repo stack."""
from __future__ import annotations

import tempfile
from pathlib import Path

from app.executor.detect import detect_test_plan


def _d() -> Path:
    return Path(tempfile.mkdtemp())


def test_detects_node_build():
    d = _d()
    (d / "package.json").write_text('{"scripts": {"build": "vite build", "test": "vitest"}}')
    plan = detect_test_plan(d)
    assert plan and plan.label == "node"
    assert plan.setup[0][0] == "npm"                 # install first (setup)
    assert ["npm", "run", "build"] in plan.verify    # prefers build as the gate
    assert plan.env.get("CI") == "true"


def test_detects_node_in_subdir():
    d = _d()
    (d / "frontend").mkdir()
    (d / "frontend" / "package.json").write_text('{"scripts": {"test": "jest"}}')
    plan = detect_test_plan(d)
    assert plan and plan.workdir.name == "frontend"
    assert ["npm", "run", "test"] in plan.verify


def test_detects_python():
    d = _d()
    (d / "pyproject.toml").write_text("[project]\nname='x'\n")
    plan = detect_test_plan(d)
    assert plan and plan.label == "python"
    assert plan.verify == [["python", "-m", "pytest", "-q"]]
    assert plan.setup == []


def test_detects_go():
    d = _d()
    (d / "go.mod").write_text("module x\n")
    plan = detect_test_plan(d)
    assert plan and plan.label == "go"


def test_none_when_unrecognized():
    d = _d()
    (d / "calc.py").write_text("x = 1\n")            # loose files, no manifest
    assert detect_test_plan(d) is None
