#!/usr/bin/env bash
# Consistent PostgreSQL snapshot; never stop the live service or overwrite its database.
set -euo pipefail
umask 077
cd "${MY_ADMIN_DIR:-/opt/my-admin}"
root="${MY_ADMIN_BACKUP_DIR:-/opt/my-admin-backups}"
mkdir -p "$root"
chmod 700 "$root"
exec 9>"$root/.lock"
flock -w 120 9
tmp="$(mktemp -d "$root/.partial.XXXXXXXX")"
check_db=""
cleanup() {
  if [ -n "$check_db" ]; then
    docker compose exec -T db dropdb -U my_admin --if-exists "$check_db" >/dev/null 2>&1 || true
  fi
  if [ -n "$tmp" ]; then rm -rf -- "$tmp"; fi
}
trap cleanup EXIT
# pg_dump provides a consistent snapshot while active workers continue writing.
docker compose exec -T db pg_dump -U my_admin -d my_admin --format=custom --no-owner --no-privileges > "$tmp/database.dump"
test -s "$tmp/database.dump"
docker compose exec -T db pg_restore --list < "$tmp/database.dump" > "$tmp/contents.txt"
install -m 600 "${MY_ADMIN_PREVIOUS_ENV:-.env}" "$tmp/settings.env"
# Optionally prove restoration in a disposable DB; never use the live DB as target.
if [ "${1:-}" = "--verify-restore" ]; then
  check_db="my_admin_restore_$(date -u +%s)_$$"
  docker compose exec -T db createdb -U my_admin "$check_db"
  docker compose exec -T db pg_restore -U my_admin --exit-on-error --no-owner --no-privileges -d "$check_db" < "$tmp/database.dump"
  # A new installation may have no tables before its initial migration.
  core="SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname='public' AND tablename IN ('tenants','appointments','services','history','outbox','inbox')"
  source_count=$(docker compose exec -T db psql -U my_admin -d my_admin -v ON_ERROR_STOP=1 -Atc "$core")
  restored=$(docker compose exec -T db psql -U my_admin -d "$check_db" -v ON_ERROR_STOP=1 -Atc "$core")
  if [[ "$source_count" != "$restored" ]]; then echo MY_ADMIN_RESTORE_MISMATCH; exit 1; fi
  if [[ "$restored" == 6 ]]; then
    docker compose exec -T db psql -U my_admin -d "$check_db" -v ON_ERROR_STOP=1 -Atc 'SELECT id,tenant_id,start,"end" FROM appointments LIMIT 1; SELECT id,group_id FROM tenants LIMIT 1' >/dev/null
  elif [[ "$restored" != 0 || -f "$root/.verified" ]]; then
    echo MY_ADMIN_CORE_TABLES_MISSING
    exit 1
  else
    echo MY_ADMIN_EMPTY_INITIAL_DATABASE
  fi
  docker compose exec -T db dropdb -U my_admin "$check_db"
  check_db=""
  echo MY_ADMIN_RESTORE_TEST_OK
fi
dest="$root/backup-$(date -u +%Y%m%dT%H%M%SZ)-$$"
mv "$tmp" "$dest"
tmp=""
if [[ "${restored:-}" == 6 ]]; then touch "$root/.verified"; fi
# Only prune successfully published backup directories, not other files on host.
find "$root" -maxdepth 1 -type d -name 'backup-*' -mtime +14 -exec rm -rf -- {} +
echo "MY_ADMIN_BACKUP_OK $dest"
