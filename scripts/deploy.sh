#!/usr/bin/env bash
set -euo pipefail
cd /opt/my-admin
umask 077
if ! grep -q '^POSTGRES_PASSWORD=' .env; then
  password="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
  printf '\nPOSTGRES_PASSWORD=%s\n' "$password" >> .env
fi
chmod 600 .env
docker compose up -d --no-recreate --wait --wait-timeout 120 db
# A failed backup aborts BEFORE stopping the live service.
bash scripts/backup.sh --verify-restore
docker compose build
# Test against the actual PostgreSQL service in isolated schemas, not production tables.
test_log="$(mktemp)"
trap 'rm -f "$test_log"' EXIT
test_rc=0
docker compose run --rm -T --no-deps app sh -c 'TEST_DATABASE_URL="$DATABASE_URL" python -m unittest discover -s tests -v' >"$test_log" 2>&1 || test_rc=$?
cat "$test_log"
docker compose run --rm -T --no-deps -e MY_ADMIN_RELEASE_SHA="${MY_ADMIN_RELEASE_SHA:-unknown}" app python -m app.reporter --deployment "$test_rc" <"$test_log" || echo DEPLOY_REPORT_REQUIRES_ATTENTION
if [ "$test_rc" -ne 0 ]; then
  echo POSTGRES_TESTS_FAILED_OLD_APP_UNCHANGED
  exit "$test_rc"
fi
rm -f "$test_log"
trap - EXIT
# The old app is stopped before migration; the SQLite volume is kept untouched.
old_container="$(docker compose ps -q app || true)"
old_image=""
old_public="$(docker compose ps -q public || true)"
if [ -n "$old_container" ]; then
  old_image="$(docker inspect --format '{{.Image}}' "$old_container")"
fi
rollback() {
  rc=$?
  trap - ERR
  if [ -n "$old_image" ]; then
    echo MY_ADMIN_ROLLBACK_ATTEMPT
    # Additive schema migrations permit the previous application to run.
    if [ -n "${MY_ADMIN_PREVIOUS_ENV:-}" ] && [ -s "$MY_ADMIN_PREVIOUS_ENV" ]; then
      install -m 600 "$MY_ADMIN_PREVIOUS_ENV" .env
    fi
    if docker tag "$old_image" my-admin-app:latest && docker compose up -d --no-build --force-recreate --wait --wait-timeout 120 app; then
      if [ -n "$old_public" ]; then
        docker compose up -d --no-build --force-recreate --wait --wait-timeout 120 public && echo MY_ADMIN_ROLLBACK_OK || echo MY_ADMIN_PUBLIC_ROLLBACK_FAILED
      else
        docker compose stop public && echo MY_ADMIN_ROLLBACK_OK || echo MY_ADMIN_PUBLIC_ROLLBACK_FAILED
      fi
    else
      echo MY_ADMIN_ROLLBACK_FAILED
    fi
  fi
  exit "$rc"
}
trap rollback ERR
docker compose stop app public
docker compose run --rm --no-deps app python -m app.migrate
docker compose run --rm -T --no-deps app python -m app.seed
if [ -n "${1:-}" ]; then
  docker compose run --rm -T --no-deps app python -m app.rotate_vk < "$1"
  rm -f "$1"
fi
docker compose up -d --wait --wait-timeout 120 app
docker compose up -d --no-build --wait --wait-timeout 120 public
echo MY_ADMIN_PUBLIC_LOCAL_OK
trap - ERR
bash scripts/install-backup-timer.sh || echo MY_ADMIN_BACKUP_TIMER_REQUIRES_ATTENTION
if [ "${MY_ADMIN_SKIP_EXTERNAL_PROBE:-0}" != 1 ]; then
  docker compose exec -T app python -m app.probe || echo EXTERNAL_PROBE_REQUIRES_ATTENTION
fi
docker compose exec -T app python -m app.reporter || echo PILOT_REPORT_REQUIRES_ATTENTION
docker compose ps
docker compose exec -T app python -m app.readiness || echo VK_EVENTS_REVIEW_REQUIRED
echo MY_ADMIN_INSTALL_OK
if [ "${MY_ADMIN_LIVE_TEST:-0}" = 1 ]; then
  docker compose exec -T app python -m app.acceptance || echo LIVE_ACCEPTANCE_REQUIRES_ATTENTION
fi
