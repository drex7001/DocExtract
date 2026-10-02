# Upgrading

DocExtract follows semantic versioning: patch releases fix bugs, minor releases add features (and migrations), a major
release may remove something deprecated for at least one minor release. The public API is versioned separately
(`/v1`): it only grows; breaking changes would come as `/v2`, with `/v1` kept at least 12 months after.

## The procedure

1. **Back up** the database and the storage ([self-hosting.md → Backups](self-hosting.md#backups)).
2. **Read the notes** below for every version between yours and the new one.
3. **Pull and restart.**
   - Compose: `git pull` (or set `DOCEXTRACT_IMAGE` to the new tag), then
     `docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build`. The `migrate` service runs
     before `app` starts.
   - Helm: `helm upgrade docextract deploy/helm/docextract -f my-values.yaml --set image.tag=<new> --wait`. New API
     pods migrate before they start; old pods keep serving meanwhile, so migrations are always additive.
4. **Check**: `docextract doctor` (migrations at head, everything green).

Migrations are forward-only: there is no downgrade. To go back, restore the backup. Running an older image against a
newer database is not supported.

`docextract migrate` is safe to run any time and from several places at once (it takes a PostgreSQL advisory lock):
it applies what's missing and updates the built-in templates and plans.

## Switching between the full and the community image

The default image contains the Enterprise plugins (`ee/`, inactive without a licence); `--build-arg
EDITION=community` builds a pure AGPL image without them. Both run on the same database. The full image also creates
the Enterprise tables (verified domains, SSO and SCIM state); the community image leaves them alone and migrates the
rest as usual — its `doctor` says which revisions belong to the plugins it doesn't have.

## Version notes

### 0.1 (the first release: self-host packaging, Enterprise, hardening)

- Migration `0011`: an `admin_access` row-level-security policy for the admin role on every protected table, so it no
  longer needs `BYPASSRLS` (D-043). Existing installations keep working with BYPASSRLS; once migrated you may drop it
  (as the superuser: `ALTER ROLE docextract_admin NOBYPASSRLS`) — `doctor`'s `rls.admin_role` check confirms the
  policies cover every table. Logical dumps as the admin role need `pg_dump --enable-row-security`.
- Database TLS: libpq parameters (`sslmode`, `sslrootcert`, `sslcert`, `sslkey`) in the database URLs now reach both
  drivers; `?ssl=require` keeps working. New: `DOCEXTRACT_DATABASE_CA_CERT_PEM`. An unknown `sslmode` is refused at
  start.
- New, optional: `DOCEXTRACT_KMS_KEY_ARN` / `DOCEXTRACT_KMS_PREVIOUS_KEY_ARNS` (AWS KMS; then
  `DOCEXTRACT_ENCRYPTION_MASTER_KEY` is only needed to read older values until `rotate-keys` has moved them),
  `DOCEXTRACT_CLOUDWATCH_METRICS_NAMESPACE` (scheduler), `DOCEXTRACT_BOOTSTRAP_USER` / `_PASSWORD`
  (`docextract bootstrap-db`).
- With billing on, sign-ups from disposable email domains are refused (`400 disposable_email`).
- Logs: the HTTP clients' request lines (`httpx`, `httpx2`) are no longer logged at INFO; `/files/byo/<token>` paths
  are logged without the token. Responses no longer carry `server: uvicorn`.
- `GET /api/internal/status` and the `/status` page (public).

- Migration `0010`: organizations' own storage buckets and LLM keys, custom roles, the BYO-LLM add-on. Migration
  `ee_0001` (full image): verified domains, SAML and SCIM state.
- New settings, all optional: `DOCEXTRACT_LICENSE_KEY`, `DOCEXTRACT_PADDLE_DISCOUNT_BYO_LLM` (cloud).
- `docextract migrate --check` exits non-zero until the database is at the code's migrations (what the Helm chart's
  pods wait on).
- Compose: a `caddy` profile for automatic HTTPS; the app's port can be bound to localhost
  (`DOCEXTRACT_HTTP_PORT=127.0.0.1:8000`).
- Prometheus: no metric was renamed; the Grafana dashboard is new.
