# apiary-backend

Product API for Apiary. Owns its **own Postgres** (orgs/users/workspaces/settings).
Reads engine state **only** over the engine's read-only export interface — it never
opens the engine's SQLite. Frontend talks only to this service via the generated
OpenAPI client.

Read-only dashboard slice. Auth, multi-tenant orgs, and write-back are later stages
(seams are scaffolded, not implemented).

## Stack

FastAPI · SQLAlchemy 2.0 · Alembic · Postgres (psycopg) · httpx · Pydantic v2.

## Architecture

```
frontend ──(generated client, OpenAPI)──▶ apiary-backend ──┬─▶ Postgres (product tables ONLY)
                                                            └─▶ engine export http://127.0.0.1:8787 (READ-ONLY /v1/*)
```

- `app/engine_client.py` — the only path to engine data (HTTP/JSON, never SQLite).
- `app/metrics.py` — product metrics computed here from engine data.
- `app/deps.py` — auth + workspace SEAMS (stub dev user; first workspace, else default).
- `app/models.py` — product Postgres schema. No engine data.

## Run (dev)

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e .
cp .env.example .env          # set DATABASE_URL + ENGINE_EXPORT_URL

alembic upgrade head          # create product tables
python -m scripts.seed_dev    # one dev org/user/workspace

# in the engine repo / host, publish engine state:
#   apiary export             # serves http://127.0.0.1:8787

uvicorn app.main:app --reload --port 8000
# docs: http://localhost:8000/docs   api: http://localhost:8000/api/v1
```

Generate the OpenAPI spec for the frontend:

```sh
python -m scripts.export_openapi   # -> openapi.json
```

## Endpoints (read-only)

`GET /api/v1/{health,context,fleet,queue,decisions,attempts,metrics}`

No secrets are committed; all config is via env (`.env.example`).
