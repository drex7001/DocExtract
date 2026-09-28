"""Row-Level Security helpers (ARCHITECTURE.md §6.3).

Policies compare `organization_id` with `app_current_org_id()`, which reads the transaction-local
setting `app.org_id` (unset → NULL → no rows). `tenant_session` is the only way tenant data is
touched: it opens a transaction and sets the org before yielding.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.db.engine import Database

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")

CURRENT_ORG_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION app_current_org_id() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT NULLIF(current_setting('app.org_id', true), '')::uuid $$
"""


async def set_tenant(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Scope the current transaction to `org_id` (equivalent to `SET LOCAL app.org_id`)."""
    await session.execute(text("SELECT set_config('app.org_id', :org_id, true)"), {"org_id": str(org_id)})


@asynccontextmanager
async def tenant_session(db: Database, org_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to one organization; commits on success, rolls back on error.

    Don't call `commit()` inside: the org setting is transaction-local, so a second transaction in
    the same session would see no tenant rows at all (safe, but surprising).
    """
    async with db.sessionmaker() as session, session.begin():
        await set_tenant(session, org_id)
        yield session


def tenant_rls_statements(
    table: str, *, org_column: str = "organization_id", shared_null_rows: bool = False
) -> list[str]:
    """SQL that enables and forces RLS on a tenant table.

    `shared_null_rows=True` (built-in templates, platform storage config — D-004): rows whose org
    column is NULL are readable by every org; all writes are restricted to the current org.
    """
    if not (_IDENTIFIER.match(table) and _IDENTIFIER.match(org_column)):
        raise ValueError("table and column must be plain lower-case identifiers")
    own = f"{org_column} = app_current_org_id()"
    statements = [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
    ]
    if shared_null_rows:
        statements += [
            f"CREATE POLICY tenant_read ON {table} FOR SELECT USING ({org_column} IS NULL OR {own})",
            f"CREATE POLICY tenant_write ON {table} FOR ALL USING ({own}) WITH CHECK ({own})",
        ]
    else:
        statements.append(f"CREATE POLICY tenant_isolation ON {table} FOR ALL USING ({own}) WITH CHECK ({own})")
    return statements
