#!/usr/bin/env bash
# Detect an existing proxy; never replace it or edit its configuration.
set -euo pipefail
cd /opt/my-admin
domain="${1:?domain required}"
expected_ip="${2:?server IPv4 required}"
if ! [[ "$domain" =~ ^[a-zA-Z0-9.-]+\.[a-zA-Z0-9-]+$ ]]; then echo MY_ADMIN_INVALID_DOMAIN; exit 2; fi
if ! [[ "$expected_ip" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then echo MY_ADMIN_INVALID_IP; exit 2; fi
exec 9>/opt/my-admin-publish.lock
flock -n 9 || { echo MY_ADMIN_PUBLISH_ALREADY_RUNNING; exit 1; }
if ! docker compose ps --status running --services | grep -qx public; then
  echo MY_ADMIN_PUBLIC_CONTAINER_NOT_RUNNING
  exit 1
fi
docker network inspect my-admin-public-web >/dev/null
if ! grep -Fxq "PUBLIC_BASE_URL=https://$domain" .env; then
  echo MY_ADMIN_PUBLIC_URL_NOT_CONFIGURED
  echo "Run the installer with -PublicUrl https://$domain before PublishOnly."
  exit 1
fi
dns_ok=0
if python3 - "$domain" "$expected_ip" <<'PY'
import socket,sys
try:
    addresses={r[4][0] for r in socket.getaddrinfo(sys.argv[1],443,type=socket.SOCK_STREAM)}
except socket.gaierror:
    addresses=set()
print("DNS_ADDRESSES="+",".join(sorted(addresses)))
# This setup has a single IPv4 VPS; stale A/AAAA records can route clients elsewhere.
sys.exit(0 if addresses=={sys.argv[2]} else 1)
PY
then dns_ok=1; else echo MY_ADMIN_DNS_PENDING_OR_EXTRA_ADDRESSES; fi
if [ "${3:-}" != npm-only ] && [ "$dns_ok" = 1 ] && python3 app/public_probe.py "$domain"; then exit 0; fi

# An existing Nginx Proxy Manager can reach only the isolated public network.
if ! inventory="$(docker ps -a --format '{{.Names}} {{.Image}} {{.State}}')"; then
  echo MY_ADMIN_PROXY_INVENTORY_FAILED
  exit 1
fi
mapfile -t proxies < <(awk 'tolower($2) ~ /nginx-proxy-manager|npmplus/ {print $1}' <<<"$inventory")
if [ "${#proxies[@]}" -gt 1 ]; then
  echo MY_ADMIN_MULTIPLE_PROXIES_REVIEW_REQUIRED
  exit 0
fi
if [ "${#proxies[@]}" -eq 1 ]; then
  proxy="${proxies[0]}"
  if ! awk -v name="$proxy" '$1==name && $3=="running" {ok=1} END {exit !ok}' <<<"$inventory"; then
    echo "MY_ADMIN_NPM_NOT_RUNNING container=$proxy"
    exit 0
  fi
  if ! docker inspect --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{println}}{{end}}' "$proxy" | grep -qx my-admin-public-web; then
    docker network connect my-admin-public-web "$proxy"
  fi
  echo "MY_ADMIN_NPM_READY container=$proxy"
  echo "Proxy Host: $domain -> http://my-admin-master-web:8080"
  echo "SSL: Request a new Let's Encrypt certificate, Force SSL. Do not route to port 8790."
  echo "After saving, rerun PublishOnly to check HTTPS."
  exit 0
fi

if [ "${3:-}" = npm-only ]; then echo MY_ADMIN_NPM_REQUIRED; exit 1; fi
export PUBLIC_DOMAIN="$domain"
edge=(docker compose --project-name my-admin-edge -f scripts/edge.compose.yml)
existing="$("${edge[@]}" ps -aq caddy)"
if [ "$dns_ok" != 1 ]; then
  echo MY_ADMIN_HTTPS_WAITING_FOR_DNS
  exit 0
fi
if [ -z "$existing" ]; then
  # Never claim ports already used by another proxy or website.
  if ! command -v ss >/dev/null; then echo MY_ADMIN_PORT_CHECK_UNAVAILABLE; exit 0; fi
  if ! listeners="$(ss -H -ltn '( sport = :80 or sport = :443 )')"; then echo MY_ADMIN_PORT_CHECK_UNAVAILABLE; exit 0; fi
  if ! mappings="$(docker ps --format '{{.Ports}}')"; then echo MY_ADMIN_PORT_CHECK_UNAVAILABLE; exit 0; fi
  if [ -n "$listeners" ] || grep -Eq '(:80->|:443->)' <<<"$mappings"; then
    echo MY_ADMIN_EXISTING_PROXY_NEEDS_HOST
    echo "Configure existing proxy for $domain -> http://127.0.0.1:8791 (host proxy), or attach its container to my-admin-public-web and use my-admin-master-web:8080."
    ss -H -ltnp '( sport = :80 or sport = :443 )' || true
    exit 0
  fi
fi
"${edge[@]}" up -d caddy
# ACME runs in the background. Keep the local installation available while DNS/TLS settles.
for _ in $(seq 1 6); do
  if python3 app/public_probe.py "$domain"; then exit 0; fi
  sleep 5
done
echo MY_ADMIN_HTTPS_CHECK_LATER
