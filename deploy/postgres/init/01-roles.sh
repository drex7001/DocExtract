#!/bin/sh
# Creates the two DocExtract database roles (D-003). Runs once on a fresh Postgres volume via
# /docker-entrypoint-initdb.d, and in CI via psql (PGHOST/PGPORT/PGUSER/PGPASSWORD from the env).
#
#   docextract_admin  owns the tables: migrations, doctor, scheduler cross-tenant jobs. It needs no BYPASSRLS:
#                     every RLS table has an `admin_access` policy for it (D-043)
#   docextract_app    no ownership, NOBYPASSRLS: every request and task; Row-Level Security applies
#
# Managed Postgres (RDS, Cloud SQL, ...): `docextract bootstrap-db` does the same as the master user; see
# docs-site/self-hosting.md.
set -eu

: "${DOCEXTRACT_DB_ADMIN_PASSWORD:?DOCEXTRACT_DB_ADMIN_PASSWORD must be set}"
: "${DOCEXTRACT_DB_APP_PASSWORD:?DOCEXTRACT_DB_APP_PASSWORD must be set}"
DB_NAME="${POSTGRES_DB:-postgres}"

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-${PGUSER:-postgres}}" --dbname "$DB_NAME" \
  -v admin_pw="$DOCEXTRACT_DB_ADMIN_PASSWORD" -v app_pw="$DOCEXTRACT_DB_APP_PASSWORD" <<'SQL'
CREATE ROLE docextract_admin LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'admin_pw';
CREATE ROLE docextract_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD :'app_pw';
SQL

if [ "$DB_NAME" != "postgres" ]; then
  psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-${PGUSER:-postgres}}" --dbname "$DB_NAME" <<SQL
ALTER DATABASE "$DB_NAME" OWNER TO docextract_admin;
REVOKE ALL ON DATABASE "$DB_NAME" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE "$DB_NAME" TO docextract_app;
SQL
fi
