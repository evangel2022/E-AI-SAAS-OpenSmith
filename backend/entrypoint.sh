#!/bin/sh
# OpenSmith backend entrypoint.
# Waits for PostgreSQL, applies Alembic migrations, then execs the container
# command (uvicorn by default).  The worker compose service overrides the
# entrypoint to `python -m app.worker` and therefore does not run migrations.
set -eu

cd /app

echo "[entrypoint] waiting for database..." >&2
python -m app.wait

echo "[entrypoint] applying database migrations (alembic upgrade head)..." >&2
alembic upgrade head

echo "[entrypoint] starting: $*" >&2
exec "$@"
