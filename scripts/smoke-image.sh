#!/usr/bin/env bash
# Smoke-test a built image the way production runs it: non-root, read-only root FS + tmpfs /tmp.
# Needs a reachable Postgres with the docextract roles and an empty database, passed as
# SMOKE_APP_URL / SMOKE_ADMIN_URL (asyncpg URLs reachable from the host network).
#   scripts/smoke-image.sh docextract:local
set -euo pipefail

image="${1:?usage: smoke-image.sh IMAGE}"
port="${SMOKE_PORT:-18090}"
: "${SMOKE_APP_URL:?}" "${SMOKE_ADMIN_URL:?}"

run=(docker run --rm --read-only --tmpfs /tmp --network host
  -e "DOCEXTRACT_DATABASE_URL=$SMOKE_APP_URL"
  -e "DOCEXTRACT_ADMIN_DATABASE_URL=$SMOKE_ADMIN_URL"
  -e "DOCEXTRACT_SECRET_KEY=smoke-test-secret-key-0123456789abcdef"
  -e "DOCEXTRACT_ENCRYPTION_MASTER_KEY=smoke-test-master-key-0123456789abcdef")

echo "== non-root user"
uid="$(docker run --rm --entrypoint id "$image" -u)"
[ "$uid" != "0" ] || { echo "image runs as root" >&2; exit 1; }
echo "uid=$uid"

echo "== migrate (read-only root FS)"
"${run[@]}" "$image" migrate

echo "== doctor (all checks must pass, Tesseract included)"
"${run[@]}" "$image" doctor

echo "== all role serves API + SPA"
name="docextract-smoke-$$"
"${run[@]}" -d --name "$name" "$image" all --port "$port" >/dev/null
trap 'docker logs "$name" 2>&1 | tail -20; docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
for _ in $(seq 1 60); do
  curl -sf "http://127.0.0.1:$port/healthz" >/dev/null && break
  sleep 1
done
curl -sf "http://127.0.0.1:$port/readyz" | grep -q '"database":"ok"'
curl -sf "http://127.0.0.1:$port/api/internal/meta" | grep -q '"name":"DocExtract"'
curl -sf "http://127.0.0.1:$port/" | grep -q '<div id="root">'
curl -sf "http://127.0.0.1:$port/documents/deep/link" | grep -q '<div id="root">'
curl -sfI "http://127.0.0.1:$port/" | grep -qi '^x-request-id: req_'
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/v1/nope")" = "404" ]
docker stop -t 30 "$name" >/dev/null
trap - EXIT
echo "image smoke test passed"
