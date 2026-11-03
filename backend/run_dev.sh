#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$(pwd)"
export PYTHONDONTWRITEBYTECODE=1
# Keep integration credentials in the local ignored env file so the backend
# can authenticate its Node-RED trigger without putting secrets in code.
if [[ -f env/.env.dev ]]; then
  set -a
  # shellcheck disable=SC1091
  . env/.env.dev
  set +a
fi
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8001}" --reload
