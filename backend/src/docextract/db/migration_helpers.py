"""Helpers for Alembic revision files. Import only from `backend/migrations/versions/*`."""

from __future__ import annotations

import re
from pathlib import Path

from alembic import op
from sqlalchemy.util import await_only

from docextract.db.rls import ENSURE_ADMIN_POLICIES_SQL, tenant_rls_statements, user_rls_statements

_ROLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


def app_role() -> str:
    role = op.get_context().config.attributes["app_role"]  # type: ignore[union-attr]
    if not isinstance(role, str):
        raise RuntimeError("app_role missing from Alembic config attributes; run via `docextract migrate`")
    if not _ROLE_NAME.match(role):
        raise RuntimeError(f"unsupported database role name {role!r}")
    return role


def execute_sql_script(path: Path) -> None:
    """Run a multi-statement SQL file (e.g. a vendored Procrastinate schema) in the migration
    transaction. asyncpg prepares single statements only, so the script goes to the raw driver
    connection, which uses the simple-query protocol."""
    sql = path.read_text()
    driver_connection = op.get_bind().connection.driver_connection
    await_only(driver_connection.execute(sql))  # type: ignore[union-attr]


def enable_tenant_rls(table: str, *, org_column: str = "organization_id", shared_null_rows: bool = False) -> None:
    for statement in tenant_rls_statements(table, org_column=org_column, shared_null_rows=shared_null_rows):
        op.execute(statement)


def enable_user_rls(table: str, *, user_column: str = "user_id") -> None:
    for statement in user_rls_statements(table, user_column=user_column):
        op.execute(statement)


def ensure_admin_rls_access() -> None:
    """Give the admin role (the one migrating) its `admin_access` policy on every RLS table lacking it (D-043)."""
    op.execute(ENSURE_ADMIN_POLICIES_SQL)


def create_lookup_function(signature: str, returns: str, body: str) -> None:
    """A narrow pre-authentication lookup (D-004): SECURITY DEFINER (runs as the admin role, which passes RLS through
    its `admin_access` policies), search_path pinned, executable only by the app role. Return ids only."""
    role = app_role()
    op.execute(
        f"CREATE FUNCTION {signature} RETURNS {returns} LANGUAGE sql STABLE SECURITY DEFINER "
        f"SET search_path = pg_catalog, public AS $$ {body} $$"
    )
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION {signature} TO "{role}"')
