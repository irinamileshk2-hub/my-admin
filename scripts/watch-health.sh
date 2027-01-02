#!/usr/bin/env bash
# Independent from the Python workers. Never start intentionally stopped services.
set -euo pipefail
cd "${MY_ADMIN_DIR:-/opt/my-admin}"
state="${MY_ADMIN_HEALTH_DIR:-/run/my-admin-watch}"
mkdir -p "$state"
exec 8>"${MY_ADMIN_DEPLOY_LOCK:-/opt/my-admin-deploy.lock}"
flock -n 8 || exit 0
now=$(date +%s)
fail=0
for service in db app public; do
  id=$(docker compose ps -q "$service")
  status=absent
  if [[ -n "$id" ]]; then
    status=$(docker inspect -f '{{.State.Health.Status}}' "$id")
  fi
  if [[ "$status" == healthy ]]; then
    rm -f "$state/$service.count"
    continue
  fi
  echo "MY_ADMIN_CHECK $service $status"
  fail=1
  if [[ "$service" == db ]]; then break; fi
  if [[ "$status" != unhealthy ]]; then continue; fi
  count=$(cat "$state/$service.count" 2>/dev/null || echo 0)
  last=$(cat "$state/$service.last" 2>/dev/null || echo 0)
  echo "$((count+1))" > "$state/$service.count"
  if ((count>=2 && now-last>=1800)); then
    echo "$now" > "$state/$service.last"
    echo "MY_ADMIN_RESTART $service"
    docker compose restart --no-deps "$service"
    rm -f "$state/$service.count"
  fi
done
root="${MY_ADMIN_BACKUP_DIR:-/opt/my-admin-backups}"
if [[ ! -f "$root/.verified" ]] || ((now-$(stat -c %Y "$root/.verified")>108000)); then
  echo MY_ADMIN_BACKUP_OVERDUE
  fail=1
fi
exit "$fail"
