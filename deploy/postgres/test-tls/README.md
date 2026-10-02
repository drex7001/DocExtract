# Test-only TLS fixtures

**Never use these anywhere but the test suite.** The private key is public by design: it belongs to the TLS-only
PostgreSQL that `backend/tests/test_db_tls.py` connects to (`postgres-tls-test` in `deploy/docker-compose.test.yml`,
started by `docker run` in CI). Regenerate with `uv run python scripts/make_test_tls.py`.

- `ca.crt` — the test certificate authority; `server.crt` / `server.key` — localhost, 127.0.0.1 and postgres-tls-test, signed by it
- `other-ca.crt` — an unrelated authority the tests expect to be refused
- `pg_hba.conf` — refuses every connection without TLS
