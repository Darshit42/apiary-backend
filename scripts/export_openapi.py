"""Emit the OpenAPI spec to openapi.json for the frontend's typed client codegen.

    python -m scripts.export_openapi

This is the source of the frontend <-> backend contract. The frontend generates
its client from this file; it never hand-writes API types.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.main import app


def main() -> None:
    spec = app.openapi()
    out = Path("openapi.json")
    out.write_text(json.dumps(spec, indent=2))
    paths = len(spec.get("paths", {}))
    print(f"wrote {out} ({paths} paths, openapi {spec.get('openapi')})")


if __name__ == "__main__":
    main()
