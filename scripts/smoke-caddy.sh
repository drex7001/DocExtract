#!/usr/bin/env bash
# The self-host production stack behind the `caddy` profile (automatic HTTPS): builds the image, starts Postgres, the
# migration, the app and Caddy for `localhost` (a certificate from Caddy's local CA), and checks the API, the SPA and
# the security headers through TLS. Its own Compose project and throwaway secrets; everything is removed at the end.
#   bash scripts/smoke-caddy.sh            # HTTPS on 127.0.0.1:${SMOKE_HTTPS_PORT:-8443}
set -euo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-docextract-caddy-smoke}"
https_port="${SMOKE_HTTPS_PORT:-8443}"
secret() { od -An -tx1 -N24 /dev/urandom | tr -d ' \n'; }

env_file="$(mktemp)"
cat >"$env_file" <<ENV
DOCEXTRACT_POSTGRES_PASSWORD=$(secret)
DOCEXTRACT_DB_ADMIN_PASSWORD=$(secret)
DOCEXTRACT_DB_APP_PASSWORD=$(secret)
DOCEXTRACT_SECRET_KEY=$(secret)$(secret)
DOCEXTRACT_ENCRYPTION_MASTER_KEY=$(secret)$(secret)
DOCEXTRACT_DOMAIN=localhost
DOCEXTRACT_PUBLIC_BASE_URL=https://localhost:${https_port}
DOCEXTRACT_HTTP_PORT=127.0.0.1:${SMOKE_APP_PORT:-18000}
DOCEXTRACT_HTTPS_PORT=${https_port}
DOCEXTRACT_HTTP_REDIRECT_PORT=${SMOKE_HTTP_PORT:-8080}
DOCEXTRACT_FORWARDED_ALLOW_IPS=172.16.0.0/12,192.168.0.0/16,10.0.0.0/8
DOCEXTRACT_APT_CHECK_DATE=${DOCEXTRACT_APT_CHECK_DATE:-true}
ENV
compose() { docker compose -f deploy/docker-compose.yml --env-file "$env_file" --profile caddy "$@"; }
trap 'compose logs --tail 15 caddy || true; compose down -v >/dev/null 2>&1 || true; rm -f "$env_file"' EXIT

compose up -d --build --wait --wait-timeout 900
base="https://localhost:${https_port}"
for _ in $(seq 1 60); do  # Caddy issues the local certificate on the first TLS handshake
  curl -skf "$base/healthz" >/dev/null && break
  sleep 1
done
curl -skf "$base/readyz" | grep -q '"database":"ok"'
curl -skf "$base/api/internal/meta" | grep -q '"name":"DocExtract"'
curl -skf "$base/" | grep -qi '<div id="root">'
headers="$(curl -skI "$base/login")"
grep -qi '^strict-transport-security:' <<<"$headers"
grep -qi '^content-security-policy:' <<<"$headers"
# Plain HTTP is redirected to HTTPS.
curl -s -o /dev/null -w '%{http_code}' "http://localhost:${SMOKE_HTTP_PORT:-8080}/" | grep -q '^30[18]$'

trap - EXIT
compose down -v >/dev/null
rm -f "$env_file"
echo "caddy smoke test passed"
