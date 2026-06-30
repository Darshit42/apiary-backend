#!/usr/bin/env bash
# Dev convenience: start the engine export server + the backend locally.
# DATABASE_URL is read from the environment (never hardcode a secret here).
#
#   DATABASE_URL='postgresql+psycopg://...' bash scripts/dev-stack.sh
#
# Engine export -> 127.0.0.1:8787 ; backend -> 0.0.0.0:8077
set -u

APIARY_REPO_DIR="${APIARY_REPO_DIR:-/mnt/c/D/projects/Apiary}"
BACKEND_DIR="${BACKEND_DIR:-/mnt/c/D/projects/apiary-backend}"
VENV="${VENV:-$HOME/.venv-ab}"

pkill -f export-server.py 2>/dev/null
pkill -f "uvicorn app.main" 2>/dev/null
sleep 1

export APIARY_DB="${APIARY_DB:-$HOME/.apiary/apiary.db}"
export APIARY_EXPORT_ADDR="${APIARY_EXPORT_ADDR:-127.0.0.1:8787}"
nohup python3 "$APIARY_REPO_DIR/apiary/bin/export-server.py" >/tmp/apiary-export.log 2>&1 &

cd "$BACKEND_DIR" || exit 1
export ENGINE_EXPORT_URL="${ENGINE_EXPORT_URL:-http://127.0.0.1:8787}"
export FRONTEND_ORIGIN="${FRONTEND_ORIGIN:-http://localhost:5173}"
nohup "$VENV/bin/uvicorn" app.main:app --host 0.0.0.0 --port "${BACKEND_PORT:-8077}" \
  >/tmp/apiary-backend.log 2>&1 &

sleep 5
echo "engine  : $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8787/v1/health)"
echo "backend : $(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:${BACKEND_PORT:-8077}/api/v1/health)"
echo "(logs: /tmp/apiary-export.log, /tmp/apiary-backend.log)"
