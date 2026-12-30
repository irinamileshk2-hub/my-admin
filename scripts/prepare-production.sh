#!/usr/bin/env bash
# For the existing productionai.ru host. Never prune images or detach networks.
set -euo pipefail
cd /opt/my-admin
test -s .env && test -f compose.yaml || { echo EXISTING_INSTALL_REQUIRED; exit 1; }
docker inspect -f '{{.State.Running}} {{.Config.Image}}' npm-npm-1 | grep -q '^true .*nginx-proxy-manager' || { echo CHECK_NPM; exit 1; }
docker compose ps --status running --services | grep -qx db || { echo CHECK_MY_ADMIN_DB; exit 1; }
echo 'Resources before build:'
free -m
df -h /opt/my-admin /var/lib/docker
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' || true
for dir in /opt/my-admin /var/lib/docker; do
  kib=$(df -Pk "$dir" | awk 'END{print $4}')
  if (( kib < 1048576 )); then echo LOW_DISK_REVIEW; exit 1; fi
done
if [[ "${1:-}" == pause ]]; then
  for service in app runner db; do
    name="ai-team-$service-1"
    [[ "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$name")" == ai-team ]] || exit 1
  done
  docker stop -t 30 ai-team-app-1 ai-team-runner-1
  docker stop -t 30 ai-team-db-1
  echo AI_TEAM_STOPPED
fi
if [[ "${2:-}" == pause-n8n ]]; then
  # Only pause the exact containers from the inventory, never a whole Docker network.
  for c in n8n-n8n-1 n8n-prod n8n-runners-prod; do
    if ! info="$(docker inspect -f '{{.State.Running}} {{.Config.Image}}' "$c" 2>/dev/null)"; then
      echo "NOT_FOUND $c"; continue
    fi
    case "$c:$info" in
      n8n-n8n-1:true\ n8nio/n8n:*|n8n-prod:true\ n8nio/n8n:*|n8n-runners-prod:true\ n8nio/runners:*)
        docker stop -t 90 "$c";;
      *:false\ *) :;;
      *) echo "IMAGE_MISMATCH_SKIPPED $c";;
    esac
  done
  if docker inspect -f '{{.State.Running}} {{.Config.Image}}' postgres-prod 2>/dev/null | grep -q '^true postgres:'; then
    sql="SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid()"
    if count="$(docker exec postgres-prod sh -c 'exec psql -XAtw -U "${POSTGRES_USER:-postgres}" -d postgres -c "$1"' sh "$sql")" && [[ "$count" == 0 ]]; then
      docker stop -t 90 postgres-prod
    else
      echo POSTGRES_PROD_KEPT_CLIENTS_OR_UNKNOWN
    fi
  fi
fi
free -m
if awk '/^MemAvailable:/ {m=$2} /^SwapFree:/ {s=$2} END{exit !(m+s < 393216)}' /proc/meminfo; then
  echo LOW_MEMORY_REVIEW
  exit 1
fi
echo MY_ADMIN_PRECHECK_OK
