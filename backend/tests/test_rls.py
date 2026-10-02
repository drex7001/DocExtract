"""Row-Level Security proofs (ARCHITECTURE.md §6.3): the database blocks cross-tenant reads even when
application code forgets to filter by organization."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from docextract.db.engine import Database
from docextract.db.rls import tenant_rls_statements, tenant_session
from docextract.doctor import ADMIN_BLOCKED_TABLES_SQL, TENANT_TABLES_WITHOUT_RLS_SQL
from docextract.ids import uuid7
from docextract.orgs.models import Organization

from .conftest import unique_slug


@pytest.fixture
async def two_orgs(admin_db: Database) -> tuple[uuid.UUID, uuid.UUID]:
    org_a, org_b = uuid7(), uuid7()
    async with admin_db.sessionmaker() as session, session.begin():
        session.add_all(
            [
                Organization(id=org_a, name="A", slug=unique_slug("a")),
                Organization(id=org_b, name="B", slug=unique_slug("b")),
            ]
        )
    return org_a, org_b


@pytest.fixture
async def probe_table(admin_db: Database) -> AsyncIterator[str]:
    """A throwaway tenant table protected by the same helper migrations use."""
    table = f"rls_probe_{uuid.uuid4().hex[:8]}"
    async with admin_db.engine.begin() as connection:
        await connection.execute(text(f"CREATE TABLE {table} (id serial PRIMARY KEY, organization_id uuid, note text)"))
        for statement in tenant_rls_statements(table, shared_null_rows=True):
            await connection.execute(text(statement))
    yield table
    async with admin_db.engine.begin() as connection:
        await connection.execute(text(f"DROP TABLE {table}"))


async def test_app_role_cannot_bypass_rls(app_db: Database) -> None:
    async with app_db.engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT rolsuper, rolbypassrls, (SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
                    " AND tableowner = current_user) FROM pg_roles WHERE rolname = current_user"
                )
            )
        ).one()
    assert tuple(row) == (False, False, 0)


async def test_every_tenant_table_has_rls_enabled_and_forced(admin_db: Database) -> None:
    async with admin_db.engine.connect() as connection:
        missing = list((await connection.execute(text(TENANT_TABLES_WITHOUT_RLS_SQL))).scalars())
    assert missing == []


async def test_admin_role_reads_and_writes_across_tenants_without_bypassrls(
    admin_db: Database, two_orgs: tuple[uuid.UUID, uuid.UUID]
) -> None:
    """Managed PostgreSQL can't grant BYPASSRLS (D-043): the admin role passes RLS through its policies only."""
    async with admin_db.engine.begin() as connection:
        bypass = (
            await connection.execute(text("SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = current_user"))
        ).scalar_one()
        assert bypass is False, "the test admin role has BYPASSRLS: recreate the test database (make test-db-down)"
        ids = {"ids": list(two_orgs)}
        seen = set((await connection.execute(text("SELECT id FROM organizations WHERE id = ANY(:ids)"), ids)).scalars())
        renamed = await connection.execute(text("UPDATE organizations SET name = name || '' WHERE id = ANY(:ids)"), ids)
    assert seen == set(two_orgs)
    assert renamed.rowcount == 2  # type: ignore[attr-defined]


async def test_every_rls_table_lets_only_the_admin_role_through(admin_db: Database, app_db: Database) -> None:
    async with admin_db.engine.connect() as connection:
        assert list((await connection.execute(text(ADMIN_BLOCKED_TABLES_SQL))).scalars()) == []
        grantees = set(
            (
                await connection.execute(
                    text(
                        "SELECT DISTINCT CASE WHEN r = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(r) END "
                        "FROM pg_policy p, unnest(p.polroles) AS r WHERE p.polname = 'admin_access'"
                    )
                )
            ).scalars()
        )
    async with app_db.engine.connect() as connection:
        app_role = (await connection.execute(text("SELECT current_user"))).scalar_one()
    assert grantees == {"docextract_admin"}
    assert app_role not in grantees


async def test_deliberately_unscoped_query_only_sees_own_org(
    app_db: Database, two_orgs: tuple[uuid.UUID, uuid.UUID]
) -> None:
    org_a, org_b = two_orgs
    async with tenant_session(app_db, org_a) as session:
        # A buggy repository query: no WHERE organization_id = ... at all.
        visible = set((await session.execute(text("SELECT id FROM organizations"))).scalars())
    assert visible == {org_a}

    async with tenant_session(app_db, org_a) as session:
        # Explicitly asking for the other tenant's row still returns nothing (API would 404).
        other = (await session.execute(text("SELECT id FROM organizations WHERE id = :id"), {"id": org_b})).all()
    assert other == []


async def test_no_org_context_sees_nothing(app_db: Database, two_orgs: tuple[uuid.UUID, uuid.UUID]) -> None:
    async with app_db.sessionmaker() as session:
        assert (await session.execute(text("SELECT count(*) FROM organizations"))).scalar_one() == 0


async def test_org_setting_is_transaction_local(app_db: Database, two_orgs: tuple[uuid.UUID, uuid.UUID]) -> None:
    org_a, _ = two_orgs
    async with tenant_session(app_db, org_a) as session:
        assert (await session.execute(text("SELECT count(*) FROM organizations"))).scalar_one() == 1
    # A new transaction on a pooled connection must not inherit the previous tenant.
    async with app_db.sessionmaker() as session:
        assert (await session.execute(text("SELECT app_current_org_id()"))).scalar_one() is None
        assert (await session.execute(text("SELECT count(*) FROM organizations"))).scalar_one() == 0


async def test_cross_tenant_update_and_delete_affect_nothing(
    app_db: Database, admin_db: Database, two_orgs: tuple[uuid.UUID, uuid.UUID]
) -> None:
    org_a, org_b = two_orgs
    async with tenant_session(app_db, org_a) as session:
        updated = await session.execute(text("UPDATE organizations SET name = 'pwned'"))
        deleted = await session.execute(text("DELETE FROM organizations WHERE id = :id"), {"id": org_b})
    assert updated.rowcount == 1  # only its own row  # type: ignore[attr-defined]
    assert deleted.rowcount == 0  # type: ignore[attr-defined]
    async with admin_db.sessionmaker() as session:
        name_b = (
            await session.execute(text("SELECT name FROM organizations WHERE id = :id"), {"id": org_b})
        ).scalar_one()
    assert name_b == "B"


async def test_writes_for_another_org_are_rejected(
    app_db: Database, probe_table: str, two_orgs: tuple[uuid.UUID, uuid.UUID]
) -> None:
    org_a, org_b = two_orgs
    with pytest.raises(DBAPIError, match="row-level security"):
        async with tenant_session(app_db, org_a) as session:
            await session.execute(
                text(f"INSERT INTO {probe_table} (organization_id, note) VALUES (:org, 'x')"), {"org": org_b}
            )


async def test_shared_rows_are_readable_but_not_writable(
    app_db: Database, admin_db: Database, probe_table: str, two_orgs: tuple[uuid.UUID, uuid.UUID]
) -> None:
    org_a, org_b = two_orgs
    async with admin_db.engine.begin() as connection:
        await connection.execute(
            text(f"INSERT INTO {probe_table} (organization_id, note) VALUES (NULL, 'built-in'), (:a, 'a'), (:b, 'b')"),
            {"a": org_a, "b": org_b},
        )
    async with tenant_session(app_db, org_a) as session:
        notes = set((await session.execute(text(f"SELECT note FROM {probe_table}"))).scalars())
        changed = await session.execute(text(f"UPDATE {probe_table} SET note = 'edited' WHERE organization_id IS NULL"))
    assert notes == {"built-in", "a"}
    assert changed.rowcount == 0  # type: ignore[attr-defined]
