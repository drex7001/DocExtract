#!/usr/bin/env bash
# CI: the TLS-only PostgreSQL of the database TLS tests (postgres-tls-test in deploy/docker-compose.test.yml, which
# `make test-db` starts locally) with freshly generated test-only certificates (deploy/postgres/test-tls/).
set -euo pipefail
image="${POSTGRES_IMAGE:?POSTGRES_IMAGE must name the pinned postgres image}"
port="${DOCEXTRACT_TEST_PG_TLS_PORT:-55433}"
uv run python scripts/make_test_tls.py
docker run -d --name pg-tls-test -p "127.0.0.1:${port}:5432" -e POSTGRES_PASSWORD=postgres \
  -v "$PWD/deploy/postgres/test-tls:/tls-src:ro" --tmpfs /var/lib/postgresql/data --entrypoint sh "$image" -c '
    install -d -o postgres -m 700 /tls && install -o postgres -m 600 /tls-src/server.key /tls/server.key &&
    install -o postgres -m 644 /tls-src/server.crt /tls/server.crt &&
    install -o postgres -m 644 /tls-src/pg_hba.conf /tls/pg_hba.conf &&
    exec docker-entrypoint.sh postgres -c fsync=off -c ssl=on -c ssl_cert_file=/tls/server.crt \
      -c ssl_key_file=/tls/server.key -c hba_file=/tls/pg_hba.conf'
for _ in $(seq 1 60); do
  docker exec pg-tls-test pg_isready -h 127.0.0.1 -U postgres -q && exit 0
  sleep 1
done
docker logs pg-tls-test
exit 1
