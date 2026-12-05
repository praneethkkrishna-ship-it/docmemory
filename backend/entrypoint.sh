#!/bin/sh
set -e
# Apply DB migrations (idempotent). On Cloud Run you may instead run them once via a Cloud Run Job.
if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
  alembic upgrade head
fi
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8080}" --no-access-log --proxy-headers
