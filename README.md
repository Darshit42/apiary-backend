# apiary-backend

Product API for Apiary. Owns its **own Postgres** (orgs/users/workspaces/settings).
Reads engine state **only** over the engine's read-only export interface — it never
opens the engine's SQLite. Frontend talks only to this service via the generated
OpenAPI client.

Multi-tenant dashboard API with **real session auth**: orgs are the tenant
boundary, users join orgs through memberships with per-org roles
(owner/admin/member), org-owned data is structurally isolated (see Multi-tenancy),
and identity is a verified server-side session (see Authentication). Billing and
write-back are later stages (seams are scaffolded, not implemented).

## Stack

FastAPI · SQLAlchemy 2.0 · Alembic · Postgres (psycopg) · httpx · Pydantic v2.

## Architecture

```
frontend ──(generated client, OpenAPI)──▶ apiary-backend ──┬─▶ Postgres (product tables ONLY)
                                                            └─▶ engine export http://127.0.0.1:8787 (READ-ONLY /v1/*)
```

- `app/engine_client.py` — the only path to engine data (HTTP/JSON, never SQLite).
- `app/metrics.py` — product metrics computed here from engine data.
- `app/tenancy.py` — the org-scoped data layer; `get_tenant_context` is the one
  identity seam (now fed by the verified session).
- `app/auth.py` + `app/routers/auth.py` — session auth (see Authentication).
- `app/security.py` — argon2 password hashing + opaque-token helpers.
- `app/deps.py` — maps tenant context onto router shapes (current user, workspace,
  engine client).
- `app/models.py` — product Postgres schema. No engine data.

## Multi-tenancy (structural isolation)

Org-owned tables inherit the `OrgScoped` mixin (`org_id` FK + enrollment in the
tenancy layer). Requests resolve a `TenantContext` — identity from the verified
session, active org validated against the user's memberships — and get their DB
session from `get_org_db`, which binds the session to the acting org. Global
session listeners then enforce isolation for **every** ORM statement:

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

## Repos, fleets & credentials (Stage 4a)

An org connects a GitHub repo to a workspace and assigns one of our **preset
fleets** (a global read-only catalog, `preset_fleets`, seeded by migration 0004):

- `GET /api/v1/workspaces` / `GET /api/v1/workspaces/{id}` — the org's workspaces
  with repo + masked credential + assigned fleet (org-scoped; another org's id 404s).
- `GET /api/v1/fleets` — the preset catalog.
- `POST /api/v1/workspaces/{id}/connect-repo` — owner/admin only. Validates the PAT
  against GitHub (repo readable **and** write access) *before* storing; rejects
  invalid/under-scoped tokens (422) so no bad credential is persisted.
- `POST /api/v1/workspaces/{id}/assign-fleet` — owner/admin only.

**Credential security.** The PAT is encrypted at rest with Fernet (`app/crypto.py`,
key from `CREDENTIAL_ENCRYPTION_KEY`), stored in the org/workspace-scoped
`credentials` table, decrypted only in memory when calling GitHub, and never
returned or logged — the API shows only `connected` / last-4 / login. The
**credential-provider seam** (`app/credentials.py`) hides PAT-vs-App behind
`get_token()`, so a Stage 4b GitHub App token drops in without changing callers.
`tests/test_stage4a.py` proves cross-org isolation of repos/credentials/fleets,
that the raw token is in no DB column or response, and role enforcement.

## Hosted executor (Stage 3)

Fix jobs run PER-ORG on our infra in an **ephemeral, per-org-isolated workspace**:
sparse+shallow+partial checkout of only the predicted slice, run the agent, run
tests, return the result, **destroy the workspace** — client code never persists.

- **Executor seam** (`app/executor/`): an `Executor` takes a `FixJob` and returns
  `{diff, tests, files_changed, tokens, cost}`. `HostedExecutor` is built;
  `RunnerExecutor` (client self-hosted runner) is a defined stub — `executor_for(mode)`
  picks by `workspace.execution_mode` and callers are agnostic. The `AgentStrategy`
  is the seam where the real Claude agent plugs in.
- **Ephemerality**: `ephemeral_workspace` (org+job in the dir name; never shared)
  shreds on exit — success, failure, or crash. Proven in tests.
- **Credential safety**: the token is decrypted in memory (Stage-4a provider seam),
  injected to git via `GIT_CONFIG_*` env vars — never written to `.git/config` or
  workspace disk, never logged — and dropped after checkout.
- **Size independence**: `git clone --sparse --filter=blob:none --depth 1` slices the
  working tree to the predicted paths; a 5 GB repo costs the same as a 5 MB one.
- **Enforcer verdict on the control plane** (`app/enforcer.py`): the executor
  proposes; the control plane decides on the ACTUAL returned diff (tests-must-pass,
  protected-path veto, never-merge) and only then opens the PR (`app/pr.py`). This is
  what keeps the future runner model safe — a runner can propose, only we authorize.
- **State**: `issues`/`jobs` are OrgScoped (Stage-1 layer) — not a parallel store.
  Jobs persist **metadata only** (changed paths, diff stat, outcome, PR url), never
  the diff or client code. `GET /api/v1/jobs` surfaces them per-org.

`tests/test_stage3_execution.py` is the acceptance bar (two-org isolation,
ephemerality, credential-on-disk, sparse slice, the seam, enforcer). See real runs:
`python -m scripts.run_demo_jobs` then the dashboard's Fix Jobs view.

## Authentication

Identity is a **server-side session** in an httpOnly cookie. We chose cookies over
a localStorage JWT deliberately: for a browser dashboard, httpOnly cookies are
unreadable by JS (an XSS bug cannot exfiltrate the session) and revocation is a
single DB update. The cookie holds an opaque random token; only its SHA-256 is
stored, so a tampered/forged cookie hashes to no row and is rejected — a client
cannot become another user. Passwords are argon2id (`app/security.py`).

- `POST /api/v1/auth/signup` — email+password. No invite → new org, user is owner.
  With `invite_token` → joins the invited org at the invited role.
- `POST /api/v1/auth/login` — sets the session cookie; rate-limited per email.
- `POST /api/v1/auth/logout` — revokes the session, clears the cookie.
- `GET /api/v1/auth/me` — current user, memberships, active org.
- `POST /api/v1/auth/switch-org` — set the active org (membership-gated).
- `POST /api/v1/auth/invites` — owner/admin invite an email at a role
  (`require_role(admin)`); accepted at signup or via `/invites/accept`.
- `POST /api/v1/auth/password-reset/{request,confirm}` — token flow (stub email:
  the token is returned in the response until a mail provider lands).
- `POST /api/v1/auth/verify-email/{request,confirm}` — scaffolded; enforcement is
  off unless `REQUIRE_EMAIL_VERIFICATION=true`.

The identity seam is `tenancy.get_tenant_context`: **only** its identity input
changed from the old `X-Dev-User-Email` header to `auth.get_current_session`; the
membership-gating join did not. `tests/test_auth.py` proves the auth surface
(forged/tampered/expired/revoked session → 401, wrong password → 401, no session
on a protected route → 401, rate limiting), and `tests/test_api_tenancy.py` re-proves
every isolation property over real sessions.

Cookies carry the `Secure` flag by default; over plain-http localhost set
`SESSION_COOKIE_SECURE=false` for the dev server (browsers special-case localhost,
but the http test client and curl do not).

## Run (dev)

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e .
cp .env.example .env          # set DATABASE_URL + ENGINE_EXPORT_URL

alembic upgrade head          # create product tables
python -m scripts.seed_dev    # dev org/user/membership/workspace (+ a password)

# in the engine repo / host, publish engine state:
#   apiary export             # serves http://127.0.0.1:8787

SESSION_COOKIE_SECURE=false uvicorn app.main:app --reload --port 8000
# docs: http://localhost:8000/docs   api: http://localhost:8000/api/v1
# log in as the dev user: dev@apiary.dev / devpassword
```

Generate the OpenAPI spec for the frontend:

```sh
python -m scripts.export_openapi   # -> openapi.json
```

## Endpoints

Auth: `POST /api/v1/auth/{signup,login,logout,switch-org,invites,…}`, `GET /api/v1/auth/me`.
Product (session-gated): `GET /api/v1/{workspaces,fleets}`, `POST …/connect-repo`, `POST …/assign-fleet`.
Dashboard (session-gated): `GET /api/v1/{health,context,fleet,queue,decisions,attempts,metrics}`

No secrets are committed; all config is via env (`.env.example`).
