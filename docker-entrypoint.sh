#!/usr/bin/env bash
set -euo pipefail

case "${1:-api}" in
  init)
    shift || true
    exec ichthyolith-db init "$@"
    ;;
  api)
    shift || true
    WORKERS="${ICHTHYOLITH_DB_WORKERS:-1}"
    HOST="${ICHTHYOLITH_DB_HOST:-0.0.0.0}"
    PORT="${ICHTHYOLITH_DB_PORT:-8000}"
    exec uvicorn ichthyolith_db.service.asgi:app \
      --host "${HOST}" \
      --port "${PORT}" \
      --workers "${WORKERS}" \
      "$@"
    ;;
  *)
    exec "$@"
    ;;
esac
