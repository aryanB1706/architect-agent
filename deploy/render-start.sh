#!/bin/sh
set -eu

# Render runs this script on every deploy/start. Alembic upgrades are idempotent,
# so this applies any pending migrations before the API receives traffic.
alembic upgrade head

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-10000}" \
  --proxy-headers \
  --forwarded-allow-ips="*" \
  --no-server-header
