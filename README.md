# apiary-backend

Product API for Apiary. Owns its **own Postgres** (orgs/users/workspaces/settings).
Reads engine state **only** over the engine's read-only export interface — it never
opens the engine's SQLite. Frontend talks only to this service via the generated
OpenAPI client.

Read-only dashboard slice on a **multi-tenant foundation**: orgs are the tenant
boundary, users join orgs through memberships with per-org roles
(owner/admin/member), and org-owned data is structurally isolated (see below).
Auth, billing, and write-back are later stages (seams are scaffolded, not
implemented).

## Stack

FastAPI · SQLAlchemy 2.0 · Alembic · Postgres (psycopg) · httpx · Pydantic v2.

## Architecture

```
frontend ──(generated client, OpenAPI)──▶ apiary-backend ──┬─▶ Postgres (product tables ONLY)
                                                            └─▶ engine export http://127.0.0.1:8787 (READ-ONLY /v1/*)
```

- `app/engine_client.py` — the only path to engine data (HTTP/JSON, never SQLite).
- `app/metrics.py` — product metrics computed here from engine data.
- `app/tenancy.py` — the org-scoped data layer + the auth SEAM (dev headers now,
  real sessions in Stage 2).
- `app/deps.py` — maps tenant context onto router shapes (current user, workspace,
  engine client).
- `app/models.py` — product Postgres schema. No engine data.

## Multi-tenancy (structural isolation)

Org-owned tables inherit the `OrgScoped` mixin (`org_id` FK + enrollment in the
tenancy layer). Requests resolve a `TenantContext` (dev stub: `X-Dev-User-Email` /
`X-Dev-Org-Slug` headers; Stage 2 swaps in session auth at that one seam) and get
their DB session from `get_org_db`, which binds the session to the acting org.
Global session listeners then enforce isolation for **every** ORM statement:

- SELECT/UPDATE/DELETE against an `OrgScoped` model is rewritten with
  `WHERE org_id = <bound org>` — an unfiltered `select(Workspace)` still only
  returns the acting org's rows;
- a session with **no** bound org that touches org-owned data raises, so holding
  a raw `get_db` session is not a bypass;
- new org-owned rows are auto-stamped with the bound org; writing a row carrying
  another org's id raises;
- `text()`/Core SQL naming org-owned tables is refused outright (the layer cannot
  filter it), bulk INSERTs into org tables are refused (use `session.add`), and
  bulk UPDATEs may not reassign `org_id`;
- lazy loads are filtered too — traversing from a non-scoped parent (e.g.
  `Org.workspaces`) cannot surface another org's rows.

Seeds/admin tooling must opt out explicitly via `tenancy.unscoped_session()`.
`tests/test_isolation.py` is the acceptance bar: two seeded orgs, acting as org A,
org B's rows are never visible (`pytest tests/`, needs the local Postgres).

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
