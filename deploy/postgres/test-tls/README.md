# Test-only TLS fixtures

**Never use these anywhere but the test suite.** They belong to the TLS-only PostgreSQL that
`backend/tests/test_db_tls.py` connects to (`postgres-tls-test` in `deploy/docker-compose.test.yml`, started by
`scripts/start-tls-postgres.sh` in CI). Nothing but this README and `pg_hba.conf` is committed: `make test-db` and CI
generate the certificates and key with `uv run python scripts/make_test_tls.py` (`--force` regenerates; restart the
service afterwards).

- `ca.crt` — the test certificate authority; `server.crt` / `server.key` — localhost, 127.0.0.1 and postgres-tls-test, signed by it
- `other-ca.crt` — an unrelated authority the tests expect to be refused
- `pg_hba.conf` — refuses every connection without TLS
