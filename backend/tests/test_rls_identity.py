"""RLS proofs for the identity tables (migration 0002, D-004): deliberately unscoped queries only ever
see the current org's / current user's rows; pre-auth lookups are narrow SECURITY DEFINER functions."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError

from docextract.audit.models import AuditLogEntry
from docextract.auth.models import ApiKey, User, UserIdentity, UserSession, UserToken
from docextract.db.engine import Database
from docextract.db.rls import scoped_session, tenant_session
from docextract.ids import uuid7
from docextract.orgs.models import Invitation, Membership, Organization

from .conftest import unique_slug

LATER = datetime.now(UTC) + timedelta(days=1)


@dataclass
class World:
    org_a: uuid.UUID
    org_b: uuid.UUID
    alice: uuid.UUID  # member of A
    bob: uuid.UUID  # member of B
    carol: uuid.UUID  # member of A and B
    tokens: dict[str, bytes]


@pytest.fixture
async def world(admin_db: Database) -> World:
    org_a, org_b = uuid7(), uuid7()
    alice, bob, carol = uuid7(), uuid7(), uuid7()
    tokens = {name: uuid.uuid4().bytes * 2 for name in ("session", "reset", "invite", "session_b")}
    prefix_a = f"dx_live_{uuid.uuid4().hex[:8]}"
    async with admin_db.sessionmaker() as session, session.begin():
        session.add_all(
            [
                Organization(id=org_a, name="A", slug=unique_slug("a")),
                Organization(id=org_b, name="B", slug=unique_slug("b")),
                *(
                    User(id=uid, email=f"{uuid.uuid4().hex}@example.com", name=n)
                    for uid, n in ((alice, "Alice"), (bob, "Bob"), (carol, "Carol"))
                ),
            ]
        )
        await session.flush()
        session.add_all(
            [
                Membership(organization_id=org_a, user_id=alice, role="owner"),
                Membership(organization_id=org_b, user_id=bob, role="owner"),
                Membership(organization_id=org_a, user_id=carol, role="reviewer"),
                Membership(organization_id=org_b, user_id=carol, role="developer"),
                Invitation(
                    organization_id=org_a,
                    email="new-a@example.com",
                    role="developer",
                    expires_at=LATER,
                    token_hash=tokens["invite"],
                ),
                Invitation(organization_id=org_b, email="new-b@example.com", role="developer", expires_at=LATER),
                ApiKey(
                    organization_id=org_a,
                    name="a",
                    mode="live",
                    prefix=prefix_a,
                    hash=b"h" * 32,
                    scopes=["extractions:read"],
                ),
                ApiKey(
                    organization_id=org_b,
                    name="b",
                    mode="live",
                    prefix=f"dx_live_{uuid.uuid4().hex[:8]}",
                    hash=b"h" * 32,
                    scopes=["extractions:read"],
                ),
                UserSession(user_id=alice, token_hash=tokens["session"], last_seen_at=LATER, expires_at=LATER),
                UserSession(user_id=bob, token_hash=tokens["session_b"], last_seen_at=LATER, expires_at=LATER),
                UserToken(user_id=alice, purpose="reset_password", token_hash=tokens["reset"], expires_at=LATER),
                UserToken(user_id=bob, purpose="verify_email", token_hash=uuid.uuid4().bytes, expires_at=LATER),
                UserIdentity(user_id=alice, provider="google", subject=f"sub-{alice}"),
                UserIdentity(user_id=bob, provider="google", subject=f"sub-{bob}"),
                AuditLogEntry(organization_id=org_a, actor_user_id=alice, action="org.updated"),
                AuditLogEntry(organization_id=org_b, actor_user_id=bob, action="org.updated"),
                AuditLogEntry(organization_id=None, actor_user_id=alice, action="user.login"),
            ]
        )
    tokens["api_prefix_a"] = prefix_a.encode()
    return World(org_a, org_b, alice, bob, carol, tokens)


@pytest.mark.parametrize("table", ["memberships", "invitations", "api_keys", "audit_log"])
async def test_unscoped_query_on_tenant_table_sees_only_own_org(app_db: Database, world: World, table: str) -> None:
    async with tenant_session(app_db, world.org_a) as session:
        orgs = set((await session.execute(text(f"SELECT organization_id FROM {table}"))).scalars())
    assert orgs == {world.org_a}


@pytest.mark.parametrize("table", ["sessions", "user_tokens", "user_identities"])
async def test_unscoped_query_on_user_table_sees_only_own_rows(app_db: Database, world: World, table: str) -> None:
    async with scoped_session(app_db, user_id=world.alice) as session:
        owners = set((await session.execute(text(f"SELECT user_id FROM {table}"))).scalars())
    assert owners == {world.alice}
    async with tenant_session(app_db, world.org_a) as session:  # org scope alone reveals nothing
        assert (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == 0


@pytest.mark.parametrize(
    "table",
    [
        "users",
        "memberships",
        "sessions",
        "user_tokens",
        "user_identities",
        "invitations",
        "api_keys",
        "audit_log",
        "organizations",
    ],
)
async def test_no_scope_sees_nothing(app_db: Database, world: World, table: str) -> None:
    async with app_db.sessionmaker() as session:
        assert (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == 0


async def test_users_visible_to_self_and_to_orgs_they_belong_to(app_db: Database, world: World) -> None:
    async with scoped_session(app_db, user_id=world.alice) as session:
        assert set((await session.execute(text("SELECT id FROM users"))).scalars()) == {world.alice}
    async with tenant_session(app_db, world.org_a) as session:
        assert set((await session.execute(text("SELECT id FROM users"))).scalars()) == {world.alice, world.carol}


async def test_user_sees_own_memberships_and_orgs_across_orgs(app_db: Database, world: World) -> None:
    async with scoped_session(app_db, user_id=world.carol) as session:
        memberships = set((await session.execute(text("SELECT organization_id FROM memberships"))).scalars())
        orgs = set((await session.execute(text("SELECT id FROM organizations"))).scalars())
        # ...but cannot write memberships without the org scope
        changed = await session.execute(text("UPDATE memberships SET role = 'owner'"))
    assert memberships == orgs == {world.org_a, world.org_b}
    assert changed.rowcount == 0  # type: ignore[attr-defined]


async def test_user_scope_cannot_write_other_users_rows(app_db: Database, world: World) -> None:
    async with scoped_session(app_db, user_id=world.alice) as session:
        updated = await session.execute(text("UPDATE users SET name = 'pwned' WHERE id = :id"), {"id": world.bob})
        deleted = await session.execute(text("DELETE FROM sessions WHERE user_id = :id"), {"id": world.bob})
    assert updated.rowcount == 0  # type: ignore[attr-defined]
    assert deleted.rowcount == 0  # type: ignore[attr-defined]
    with pytest.raises(DBAPIError, match="row-level security"):
        async with scoped_session(app_db, user_id=world.alice) as session:
            await session.execute(
                text(
                    "INSERT INTO sessions (id, user_id, token_hash, last_seen_at, expires_at) "
                    "VALUES (:id, :uid, :h, now(), now())"
                ),
                {"id": uuid7(), "uid": world.bob, "h": uuid.uuid4().bytes},
            )


async def test_app_role_cannot_grant_platform_admin(app_db: Database, world: World) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with scoped_session(app_db, user_id=world.alice) as session:
            await session.execute(text("UPDATE users SET is_platform_admin = true WHERE id = :id"), {"id": world.alice})


async def test_audit_log_is_append_only_and_user_events_are_write_only(app_db: Database, world: World) -> None:
    for statement in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with tenant_session(app_db, world.org_a) as session:
                await session.execute(text(statement))

    async with scoped_session(app_db, user_id=world.alice) as session:
        # The user's own security events are writable but not readable by any tenant or user scope.
        await session.execute(
            text("INSERT INTO audit_log (id, organization_id, actor_user_id, action) VALUES (:id, NULL, :uid, 'x')"),
            {"id": uuid7(), "uid": world.alice},
        )
        assert (await session.execute(text("SELECT count(*) FROM audit_log"))).scalar_one() == 0
    with pytest.raises(DBAPIError, match="row-level security"):
        async with scoped_session(app_db, user_id=world.alice) as session:
            await session.execute(
                text("INSERT INTO audit_log (id, organization_id, actor_user_id, action) VALUES (:id, NULL, :u, 'x')"),
                {"id": uuid7(), "u": world.bob},  # impersonating another user
            )


async def test_lookup_functions_work_before_authentication(app_db: Database, world: World) -> None:
    async with app_db.sessionmaker() as session:  # no org, no user
        session_row = (
            await session.execute(text("SELECT * FROM auth_session_lookup(:h)"), {"h": world.tokens["session"]})
        ).one()
        token_row = (
            await session.execute(
                text("SELECT * FROM auth_user_token_lookup(:h, 'reset_password')"), {"h": world.tokens["reset"]}
            )
        ).one()
        wrong_purpose = (
            await session.execute(
                text("SELECT * FROM auth_user_token_lookup(:h, 'verify_email')"), {"h": world.tokens["reset"]}
            )
        ).all()
        invite_row = (
            await session.execute(text("SELECT * FROM auth_invitation_lookup(:h)"), {"h": world.tokens["invite"]})
        ).one()
        key_row = (
            await session.execute(
                text("SELECT * FROM auth_api_key_lookup(:p)"), {"p": world.tokens["api_prefix_a"].decode()}
            )
        ).one()
        identity = (
            await session.execute(text("SELECT auth_identity_lookup('google', :s)"), {"s": f"sub-{world.alice}"})
        ).scalar_one()
        missing = (await session.execute(text("SELECT auth_user_id_by_email('nobody@example.com')"))).scalar_one()
    assert session_row.user_id == world.alice
    assert token_row.user_id == world.alice
    assert wrong_purpose == []
    assert invite_row.organization_id == world.org_a
    assert key_row.organization_id == world.org_a
    assert identity == world.alice
    assert missing is None


async def test_lookup_functions_are_narrow(admin_db: Database, migrated_database: str) -> None:
    async with admin_db.engine.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    """
                    SELECT p.proname, p.prosecdef, p.proconfig, pg_get_function_result(p.oid) AS result,
                           EXISTS (SELECT 1 FROM aclexplode(p.proacl) a
                                   WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE') AS public_execute
                    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'public' AND p.proname LIKE 'auth\\_%'
                    """
                )
            )
        ).all()
    assert {row.proname for row in rows} == {
        "auth_user_id_by_email",
        "auth_session_lookup",
        "auth_user_token_lookup",
        "auth_identity_lookup",
        "auth_invitation_lookup",
        "auth_api_key_lookup",
    }
    for row in rows:
        assert row.prosecdef, row.proname
        assert row.proconfig == ["search_path=pg_catalog, public"], row.proname
        assert not row.public_execute, row.proname
        # ids only: never hashes, emails or secrets
        returned = row.result.replace("TABLE(", "").replace(")", "").split(", ")
        assert all(part == "uuid" or part.endswith(" uuid") for part in returned), (row.proname, row.result)
