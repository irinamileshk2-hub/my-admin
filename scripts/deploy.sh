#!/usr/bin/env bash
set -euo pipefail
cd /opt/my-admin
umask 077
if ! grep -q '^POSTGRES_PASSWORD=' .env; then
  password="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
  printf '\nPOSTGRES_PASSWORD=%s\n' "$password" >> .env
fi
chmod 600 .env
docker compose build
docker compose up -d --wait --wait-timeout 120 db
# Test against the actual PostgreSQL service in isolated schemas, not production tables.
docker compose run --rm --no-deps app sh -c 'TEST_DATABASE_URL="$DATABASE_URL" python -m unittest discover -s tests -v'
# The old app is stopped before migration; the SQLite volume is kept untouched.
old_container="$(docker compose ps -q app || true)"
docker compose stop app
if ! docker compose run --rm --no-deps app python -m app.migrate; then
  if [ -n "$old_container" ]; then docker start "$old_container" || true; fi
  echo POSTGRES_MIGRATION_FAILED
  exit 1
fi
docker compose run --rm -T --no-deps app python -m app.seed
if [ -n "${1:-}" ]; then
  docker compose run --rm -T --no-deps app python -m app.rotate_vk < "$1"
  rm -f "$1"
fi
docker compose up -d --wait --wait-timeout 120 app
docker compose exec -T app python -m app.probe || echo EXTERNAL_PROBE_REQUIRES_ATTENTION
docker compose exec -T app python -m app.reporter || echo PILOT_REPORT_REQUIRES_ATTENTION
docker compose ps
echo MY_ADMIN_INSTALL_OK
if [ "${MY_ADMIN_LIVE_TEST:-0}" = 1 ]; then
  docker compose exec -T app python -m app.acceptance || echo LIVE_ACCEPTANCE_REQUIRES_ATTENTION
fi
