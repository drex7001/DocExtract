"""Organizations, the permission dependency (every role against every permission) and member management
under the owner rules (D-024)."""

from __future__ import annotations

import httpx
import pytest
from fastapi import Depends
from sqlalchemy import select

from docextract.app import create_app
from docextract.audit.models import AuditLogEntry
from docextract.auth.deps import require_permission
from docextract.auth.permissions import BUILTIN_ROLES, ROLE_PERMISSIONS, Permission, Role, can_assign_role
from docextract.db.engine import Database
from docextract.ids import decode_public_id
from docextract.orgs.models import Membership
from docextract.orgs.service import slug_candidates, slugify

from .authutil import API, ClientFactory, browser, create_org, create_user, login, signed_in
from .conftest import make_settings

P = Permission
APPROVED_MATRIX = {  # D-024, docs-site/roles.md
    Role.OWNER: set(Permission),
    Role.ADMIN: set(Permission) - {P.ORG_DELETE, P.BILLING_MANAGE},
    Role.DEVELOPER: {
        P.ORG_READ,
        P.API_KEYS_MANAGE,
        P.WEBHOOKS_MANAGE,
        P.TEMPLATES_READ,
        P.TEMPLATES_MANAGE,
        P.DOCUMENTS_WORK,
        P.DOCUMENTS_DELETE,
        P.ANALYTICS_READ,
    },
    Role.REVIEWER: {P.ORG_READ, P.TEMPLATES_READ, P.DOCUMENTS_WORK, P.ANALYTICS_READ},
    Role.CUSTOM: set(),  # the custom role's own permissions (test_custom_roles.py)
}


def test_matrix_is_the_approved_one() -> None:
    assert {role: set(perms) for role, perms in ROLE_PERMISSIONS.items()} == APPROVED_MATRIX


@pytest.mark.parametrize(
    ("actor", "target", "allowed"),
    [
        (Role.OWNER, Role.OWNER, True),
        (Role.ADMIN, Role.OWNER, False),
        (Role.ADMIN, Role.ADMIN, True),
        (Role.ADMIN, Role.REVIEWER, True),
        (Role.DEVELOPER, Role.REVIEWER, False),
        (Role.REVIEWER, Role.REVIEWER, False),
    ],
)
def test_can_assign_role(actor: Role, target: Role, allowed: bool) -> None:
    assert can_assign_role(actor, target) is allowed


async def test_every_role_against_every_permission(make_client: ClientFactory, admin_db: Database) -> None:
    app = create_app(make_settings())

    async def probe() -> dict[str, str]:
        return {"ok": "yes"}

    for permission in Permission:
        app.add_api_route(
            f"{API}/_probe/{permission.value}",
            probe,
            methods=["GET"],
            dependencies=[Depends(require_permission(permission))],
        )

    for role in BUILTIN_ROLES:
        user = await create_user(admin_db)
        org = await create_org(admin_db, (user, role))
        client = await browser(make_client, app=app)
        assert (await login(client, user.email)).status_code == 200
        for permission in Permission:
            response = await client.get(f"{API}/_probe/{permission.value}", headers={"X-DocExtract-Org": org.slug})
            expected = 200 if permission in APPROVED_MATRIX[role] else 403
            assert response.status_code == expected, (role, permission, response.text)
            if expected == 403:
                assert response.json()["error"]["code"] == "forbidden"


async def test_create_and_list_orgs(make_client: ClientFactory, admin_db: Database) -> None:
    client, _ = await signed_in(make_client, admin_db)
    assert (await client.get(f"{API}/orgs")).json() == []
    first = await client.post(f"{API}/orgs", json={"name": "Zeta Corp"})
    assert first.status_code == 201
    assert first.json()["role"] == "owner"
    assert first.json()["id"].startswith("org_")
    slug = first.json()["slug"]
    assert slug.startswith("zeta-corp")

    second = await client.post(f"{API}/orgs", json={"name": "Zeta Corp"})  # same name → suffixed slug
    assert second.json()["slug"] != slug
    names = [org["name"] for org in (await client.get(f"{API}/orgs")).json()]
    assert names == ["Zeta Corp", "Zeta Corp"]

    taken = await client.post(f"{API}/orgs", json={"name": "Other", "slug": slug})
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "slug_taken"
    for bad in ("ab", "Bad Slug", "-x-", "admin", "a--b"):
        response = await client.post(f"{API}/orgs", json={"name": "X", "slug": bad})
        assert response.json()["error"]["code"] == "invalid_slug", bad


def test_slug_derivation() -> None:
    assert slugify("Ünïcode Café & Co.") == "unicode-cafe-co"
    assert slug_candidates("Acme")[0] == "acme"
    assert slug_candidates("A")[0].startswith("a-")  # too short → suffixed
    assert slug_candidates("Admin")[0].startswith("admin-")  # reserved → suffixed
    assert slug_candidates("日本")[0].startswith("org-")


async def test_current_org_header(make_client: ClientFactory, admin_db: Database) -> None:
    client, user = await signed_in(make_client, admin_db)
    org = await create_org(admin_db, (user, Role.DEVELOPER))
    stranger = await create_user(admin_db)
    other_org = await create_org(admin_db, (stranger, Role.OWNER))

    response = await client.get(f"{API}/org", headers={"X-DocExtract-Org": org.slug.upper()})
    assert response.status_code == 200
    body = response.json()
    assert (body["slug"], body["role"]) == (org.slug, "developer")
    assert "api_keys:manage" in body["permissions"]
    assert "members:manage" not in body["permissions"]

    for slug in (other_org.slug, "does-not-exist"):  # not a member looks like not found (§6.3)
        response = await client.get(f"{API}/org", headers={"X-DocExtract-Org": slug})
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
    missing = await client.get(f"{API}/org")
    assert missing.status_code == 400


async def test_update_org(make_client: ClientFactory, admin_db: Database) -> None:
    client, user = await signed_in(make_client, admin_db)
    org = await create_org(admin_db, (user, Role.ADMIN))
    taken = await create_org(admin_db, (user, Role.OWNER))
    headers = {"X-DocExtract-Org": org.slug}
    renamed = await client.patch(f"{API}/org", json={"name": "Renamed", "slug": f"{org.slug}-x"}, headers=headers)
    assert renamed.status_code == 200
    assert (renamed.json()["name"], renamed.json()["slug"]) == ("Renamed", f"{org.slug}-x")
    headers = {"X-DocExtract-Org": f"{org.slug}-x"}
    clash = await client.patch(f"{API}/org", json={"slug": taken.slug}, headers=headers)
    assert clash.json()["error"]["code"] == "slug_taken"


async def _member_ids(client: httpx.AsyncClient, slug: str) -> dict[str, str]:
    members = (await client.get(f"{API}/org/members", headers={"X-DocExtract-Org": slug})).json()
    return {member["user"]["email"]: member["id"] for member in members}


async def test_owner_rules(make_client: ClientFactory, admin_db: Database) -> None:
    owner_client, owner = await signed_in(make_client, admin_db)
    admin = await create_user(admin_db)
    dev = await create_user(admin_db)
    org = await create_org(admin_db, (owner, Role.OWNER), (admin, Role.ADMIN), (dev, Role.DEVELOPER))
    admin_client = await browser(make_client)
    await login(admin_client, admin.email)
    headers = {"X-DocExtract-Org": org.slug}
    ids = await _member_ids(owner_client, org.slug)
    assert set(ids) == {owner.email, admin.email, dev.email}

    # Admins manage non-owners but can't touch owners or grant the owner role.
    ok = await admin_client.patch(f"{API}/org/members/{ids[dev.email]}", json={"role": "reviewer"}, headers=headers)
    assert ok.status_code == 200
    for member, role in ((owner.email, "admin"), (dev.email, "owner")):
        refused = await admin_client.patch(f"{API}/org/members/{ids[member]}", json={"role": role}, headers=headers)
        assert refused.status_code == 403, member
    assert (await admin_client.delete(f"{API}/org/members/{ids[owner.email]}", headers=headers)).status_code == 403

    # The last owner can't be demoted, removed, or leave.
    last = await owner_client.patch(f"{API}/org/members/{ids[owner.email]}", json={"role": "admin"}, headers=headers)
    assert last.json()["error"]["code"] == "last_owner"
    assert (await owner_client.post(f"{API}/org/leave", headers=headers)).json()["error"]["code"] == "last_owner"

    # Promote the admin to owner; now the first owner may step down.
    promote = await owner_client.patch(f"{API}/org/members/{ids[admin.email]}", json={"role": "owner"}, headers=headers)
    assert promote.status_code == 200
    step_down = await owner_client.patch(
        f"{API}/org/members/{ids[owner.email]}", json={"role": "developer"}, headers=headers
    )
    assert step_down.status_code == 200
    assert (
        await owner_client.patch(f"{API}/org/members/{ids[dev.email]}", json={"role": "admin"}, headers=headers)
    ).status_code == 403  # now a developer

    removed = await admin_client.delete(f"{API}/org/members/{ids[dev.email]}", headers=headers)
    assert removed.status_code == 200
    assert dev.email not in await _member_ids(admin_client, org.slug)
    assert (await owner_client.post(f"{API}/org/leave", headers=headers)).status_code == 200
    assert (await owner_client.get(f"{API}/org", headers=headers)).status_code == 404

    async with admin_db.sessionmaker() as session:
        actions = list(
            (
                await session.execute(
                    select(AuditLogEntry.action)
                    .where(AuditLogEntry.organization_id == org.id)
                    .order_by(AuditLogEntry.id)
                )
            ).scalars()
        )
        remaining = {
            (row.user_id, row.role)
            for row in (await session.execute(select(Membership).where(Membership.organization_id == org.id))).scalars()
        }
    assert actions == [
        "member.role_changed",
        "member.role_changed",
        "member.role_changed",
        "member.removed",
        "member.left",
    ]
    assert remaining == {(admin.id, "owner")}


async def test_members_of_another_org_are_not_found(make_client: ClientFactory, admin_db: Database) -> None:
    client, user = await signed_in(make_client, admin_db)
    mine = await create_org(admin_db, (user, Role.OWNER))
    stranger = await create_user(admin_db)
    theirs = await create_org(admin_db, (stranger, Role.OWNER))
    stranger_client = await browser(make_client)
    await login(stranger_client, stranger.email)
    their_member_id = (await _member_ids(stranger_client, theirs.slug))[stranger.email]
    response = await client.delete(f"{API}/org/members/{their_member_id}", headers={"X-DocExtract-Org": mine.slug})
    assert response.status_code == 404


async def test_audit_log_pagination_and_access(make_client: ClientFactory, admin_db: Database) -> None:
    client, user = await signed_in(make_client, admin_db)
    org = (await client.post(f"{API}/orgs", json={"name": "Audited"})).json()
    headers = {"X-DocExtract-Org": org["slug"]}
    for index in range(3):
        await client.patch(f"{API}/org", json={"name": f"Audited {index}"}, headers=headers)
    first = (await client.get(f"{API}/org/audit-log?limit=2", headers=headers)).json()
    assert [item["action"] for item in first["items"]] == ["org.updated", "org.updated"]
    assert first["items"][0]["meta"] == {"name": "Audited 2"}
    assert first["items"][0]["actor"]["user_email"] == user.email
    second = (await client.get(f"{API}/org/audit-log?limit=2&cursor={first['next_cursor']}", headers=headers)).json()
    assert [item["action"] for item in second["items"]] == ["org.updated", "org.created"]
    assert second["next_cursor"] is None
    # user-level events (login) never appear in an organization's log
    assert all(not item["action"].startswith("user.") for item in first["items"] + second["items"])

    reviewer = await create_user(admin_db)
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(
            Membership(organization_id=decode_public_id("org", org["id"]), user_id=reviewer.id, role="reviewer")
        )
    reviewer_client = await browser(make_client)
    await login(reviewer_client, reviewer.email)
    assert (await reviewer_client.get(f"{API}/org/audit-log", headers=headers)).status_code == 403
