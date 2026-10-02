"""Row-Level Security helpers (ARCHITECTURE.md §6.3).

Policies compare `organization_id` with `app_current_org_id()`, which reads the transaction-local
setting `app.org_id` (unset → NULL → no rows). `tenant_session` is the only way tenant data is
touched: it opens a transaction and sets the org before yielding.

User-owned rows (sessions, tokens, identities, a user's own memberships) use a second setting,
`app.user_id` / `app_current_user_id()` (D-004); `scoped_session` sets either or both.

The admin role (migrations, rotate-keys, platform-admin reads, the scheduler's cross-tenant tasks and the SECURITY
DEFINER lookups it owns) passes through a permissive `admin_access` policy on every RLS table rather than BYPASSRLS,
which managed services such as RDS can't grant (D-043). The policy names the role that creates it — migrations run as
the admin role — so the app role, which is neither that role nor a member of it, gains nothing.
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


CURRENT_USER_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION app_current_user_id() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT NULLIF(current_setting('app.user_id', true), '')::uuid $$
"""


async def set_tenant(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Scope the current transaction to `org_id` (equivalent to `SET LOCAL app.org_id`)."""
    await session.execute(text("SELECT set_config('app.org_id', :org_id, true)"), {"org_id": str(org_id)})


async def set_user(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Scope the current transaction to `user_id` (equivalent to `SET LOCAL app.user_id`)."""
    await session.execute(text("SELECT set_config('app.user_id', :user_id, true)"), {"user_id": str(user_id)})


@asynccontextmanager
async def scoped_session(
    db: Database, *, org_id: uuid.UUID | None = None, user_id: uuid.UUID | None = None
) -> AsyncIterator[AsyncSession]:
    """One transaction with the given org and/or user scope; commits on success, rolls back on error.

    Don't call `commit()` inside: the settings are transaction-local, so a second transaction in the
    same session would see no scoped rows at all (safe, but surprising).
    """
    async with db.sessionmaker() as session, session.begin():
        if org_id is not None:
            await set_tenant(session, org_id)
        if user_id is not None:
            await set_user(session, user_id)
        yield session


@asynccontextmanager
async def tenant_session(db: Database, org_id: uuid.UUID) -> AsyncIterator[AsyncSession]:
    """One transaction scoped to one organization (see `scoped_session`)."""
    async with scoped_session(db, org_id=org_id) as session:
        yield session


ADMIN_POLICY = "admin_access"


def admin_policy_statement(table: str) -> str:
    """The admin role's way past RLS on `table` (D-043); run as the admin role (`TO CURRENT_USER`)."""
    if not _IDENTIFIER.match(table):
        raise ValueError("table must be a plain lower-case identifier")
    return f"CREATE POLICY {ADMIN_POLICY} ON {table} FOR ALL TO CURRENT_USER USING (true) WITH CHECK (true)"


# Adds the admin policy to every RLS table of the public schema that lacks it (tables protected before D-043, and the
# hand-written policies of `users` / `audit_log`). Idempotent; run as the admin role.
ENSURE_ADMIN_POLICIES_SQL = """
DO $$
DECLARE target record;
BEGIN
  FOR target IN
    SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relrowsecurity
      AND NOT EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid AND p.polname = 'admin_access')
  LOOP
    EXECUTE format(
      'CREATE POLICY admin_access ON public.%I FOR ALL TO CURRENT_USER USING (true) WITH CHECK (true)', target.relname
    );
  END LOOP;
END $$
"""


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
    return [*statements, admin_policy_statement(table)]


def user_rls_statements(table: str, *, user_column: str = "user_id") -> list[str]:
    """SQL that enables and forces RLS on a table of rows owned by one user (`app.user_id`)."""
    if not (_IDENTIFIER.match(table) and _IDENTIFIER.match(user_column)):
        raise ValueError("table and column must be plain lower-case identifiers")
    own = f"{user_column} = app_current_user_id()"
    return [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY user_isolation ON {table} FOR ALL USING ({own}) WITH CHECK ({own})",
        admin_policy_statement(table),
    ]
