"""Helpers for Alembic revision files. Import only from `backend/migrations/versions/*`."""

from __future__ import annotations

import re
from pathlib import Path

from alembic import op
from sqlalchemy.util import await_only

from docextract.db.rls import tenant_rls_statements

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
