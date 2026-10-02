"""Custom roles (M10, `custom_roles`): core resolves a member's custom role on every permission check (so access
survives a lapsed licence); ee/ creates, edits and deletes roles. Nobody grants a permission they don't hold, owner-only
permissions never go into a custom role, a role in use can't be deleted, and the feature needs the edition."""

from __future__ import annotations

import importlib.util
import uuid

import pytest
from fastapi import Depends

from docextract.app import create_app
from docextract.auth.deps import require_permission
from docextract.auth.permissions import Permission
from docextract.db.engine import Database
from docextract.ids import encode_public_id, uuid7
from docextract.orgs.models import CustomRole, Membership

from .authutil import API, ClientFactory, browser, create_org, create_user, login
from .conftest import make_settings

HAS_EE = importlib.util.find_spec("docextract_ee") is not None
needs_ee = pytest.mark.skipif(not HAS_EE, reason="custom role management is in ee/")


async def _custom_role(
    admin_db: Database, org_id: uuid.UUID, *permissions: Permission, name: str = "Auditor"
) -> uuid.UUID:
    role_id = uuid7()
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(
            CustomRole(id=role_id, organization_id=org_id, name=name, permissions=sorted(p.value for p in permissions))
        )
    return role_id


async def _assign(admin_db: Database, org_id: uuid.UUID, user_id: uuid.UUID, role_id: uuid.UUID) -> None:
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Membership(organization_id=org_id, user_id=user_id, role="custom", custom_role_id=role_id))


async def test_core_resolves_a_custom_role(make_client: ClientFactory, admin_db: Database) -> None:
    """No ee/ involved: a member holding a custom role gets exactly its permissions (also with the licence gone)."""
    app = create_app(make_settings())

    async def probe() -> dict[str, str]:
        return {"ok": "yes"}

    for permission in (Permission.TEMPLATES_MANAGE, Permission.API_KEYS_MANAGE, Permission.ORG_DELETE):
        app.add_api_route(
            f"{API}/_probe/{permission.value}",
            probe,
            methods=["GET"],
            dependencies=[Depends(require_permission(permission))],
        )
    owner, member = await create_user(admin_db), await create_user(admin_db)
    org = await create_org(admin_db, (owner, "owner"))
    # Even a stored owner-only permission is never granted through a custom role.
    role_id = await _custom_role(
        admin_db, org.id, Permission.ORG_READ, Permission.TEMPLATES_MANAGE, Permission.ORG_DELETE, name="Builders"
    )
    await _assign(admin_db, org.id, member.id, role_id)
    client = await browser(make_client, app=app)
    assert (await login(client, member.email)).status_code == 200
    headers = {"X-DocExtract-Org": org.slug}
    assert (await client.get(f"{API}/_probe/templates:manage", headers=headers)).status_code == 200
    assert (await client.get(f"{API}/_probe/api_keys:manage", headers=headers)).status_code == 403
    assert (await client.get(f"{API}/_probe/org:delete", headers=headers)).status_code == 403
    current = (await client.get(f"{API}/org", headers=headers)).json()
    assert current["role"] == "custom"
    assert current["custom_role"] == {"id": encode_public_id("rol", role_id), "name": "Builders"}
    assert current["permissions"] == ["org:read", "templates:manage"]
    roles = (await client.get(f"{API}/org/roles", headers=headers)).json()
    assert [r["name"] for r in roles["custom"]] == ["Builders"]
    assert roles["custom"][0]["members"] == 1
    assert "org:delete" not in roles["assignable_permissions"]
    members = (await client.get(f"{API}/org/members", headers=headers)).json()
    assert {m["user"]["email"]: m["custom_role"] for m in members}[member.email]["name"] == "Builders"


async def test_assigning_custom_roles_needs_the_feature(make_client: ClientFactory, admin_db: Database) -> None:
    owner, member = await create_user(admin_db), await create_user(admin_db)
    org = await create_org(admin_db, (owner, "owner"), (member, "reviewer"))
    role_id = await _custom_role(admin_db, org.id, Permission.ORG_READ)
    client = await browser(make_client)
    assert (await login(client, owner.email)).status_code == 200
    headers = {"X-DocExtract-Org": org.slug}
    members = {m["user"]["email"]: m["id"] for m in (await client.get(f"{API}/org/members", headers=headers)).json()}
    response = await client.patch(
        f"{API}/org/members/{members[member.email]}",
        json={"role": "custom", "custom_role_id": encode_public_id("rol", role_id)},
        headers=headers,
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "feature_not_in_plan"
    if HAS_EE:
        created = await client.post(f"{API}/org/roles", json={"name": "X", "permissions": []}, headers=headers)
        assert created.status_code == 403
        assert created.json()["error"]["code"] == "feature_not_in_plan"


@needs_ee
async def test_managing_and_assigning_custom_roles(
    make_client: ClientFactory, admin_db: Database, enterprise: object
) -> None:
    owner, admin, member = await create_user(admin_db), await create_user(admin_db), await create_user(admin_db)
    org = await create_org(admin_db, (owner, "owner"), (admin, "admin"), (member, "reviewer"))
    headers = {"X-DocExtract-Org": org.slug}
    owner_client = await browser(make_client)
    assert (await login(owner_client, owner.email)).status_code == 200

    refused = await owner_client.post(
        f"{API}/org/roles", json={"name": "Treasurer", "permissions": ["billing:manage"]}, headers=headers
    )
    assert refused.status_code == 400
    builtin_name = await owner_client.post(
        f"{API}/org/roles", json={"name": "Admin", "permissions": []}, headers=headers
    )
    assert builtin_name.status_code == 400

    created = await owner_client.post(
        f"{API}/org/roles",
        json={
            "name": "Template editors",
            "description": "Edit templates",
            "permissions": ["org:read", "templates:read", "templates:manage"],
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    role = created.json()["custom"][0]
    assert role["permissions"] == ["org:read", "templates:manage", "templates:read"]
    duplicate = await owner_client.post(
        f"{API}/org/roles", json={"name": "template EDITORS", "permissions": []}, headers=headers
    )
    assert duplicate.status_code == 409

    members = {
        m["user"]["email"]: m["id"] for m in (await owner_client.get(f"{API}/org/members", headers=headers)).json()
    }
    assigned = await owner_client.patch(
        f"{API}/org/members/{members[member.email]}",
        json={"role": "custom", "custom_role_id": role["id"]},
        headers=headers,
    )
    assert assigned.status_code == 200, assigned.text
    member_client = await browser(make_client)
    assert (await login(member_client, member.email)).status_code == 200
    me = (await member_client.get(f"{API}/org", headers=headers)).json()
    assert "templates:manage" in me["permissions"]
    assert "documents:work" not in me["permissions"]

    # Editing the role changes the member's access at once.
    edited = await owner_client.patch(
        f"{API}/org/roles/{role['id']}", json={"permissions": ["org:read", "documents:work"]}, headers=headers
    )
    assert edited.status_code == 200, edited.text
    me = (await member_client.get(f"{API}/org", headers=headers)).json()
    assert me["permissions"] == ["documents:work", "org:read"]

    in_use = await owner_client.delete(f"{API}/org/roles/{role['id']}", headers=headers)
    assert in_use.status_code == 409
    assert in_use.json()["error"]["code"] == "role_in_use"

    # Invitations carry the custom role.
    invited = await owner_client.post(
        f"{API}/org/invitations",
        json={"email": "new-person@example.com", "role": "custom", "custom_role_id": role["id"]},
        headers=headers,
    )
    assert invited.status_code == 201, invited.text
    assert invited.json()["custom_role"]["name"] == "Template editors"
    assert invited.json()["role"] == "custom"


@needs_ee
async def test_nobody_grants_more_than_they_hold(
    make_client: ClientFactory, admin_db: Database, enterprise: object
) -> None:
    """A member manager through a custom role can't create admins or roles stronger than their own."""
    owner, manager, other = await create_user(admin_db), await create_user(admin_db), await create_user(admin_db)
    org = await create_org(admin_db, (owner, "owner"), (other, "reviewer"))
    role_id = await _custom_role(admin_db, org.id, Permission.ORG_READ, Permission.MEMBERS_MANAGE, name="People")
    await _assign(admin_db, org.id, manager.id, role_id)
    headers = {"X-DocExtract-Org": org.slug}
    client = await browser(make_client)
    assert (await login(client, manager.email)).status_code == 200
    members = {m["user"]["email"]: m["id"] for m in (await client.get(f"{API}/org/members", headers=headers)).json()}

    # `other` is a reviewer (documents:work etc.): more than the manager holds, so they can't touch them.
    promote = await client.patch(f"{API}/org/members/{members[other.email]}", json={"role": "admin"}, headers=headers)
    assert promote.status_code == 403
    invite_admin = await client.post(
        f"{API}/org/invitations", json={"email": "x@example.com", "role": "admin"}, headers=headers
    )
    assert invite_admin.status_code == 403
    stronger = await client.post(
        f"{API}/org/roles", json={"name": "Keys", "permissions": ["api_keys:manage"]}, headers=headers
    )
    assert stronger.status_code == 403
    same = await client.post(f"{API}/org/roles", json={"name": "Readers", "permissions": ["org:read"]}, headers=headers)
    assert same.status_code == 201
    unused = same.json()["custom"]
    readers = next(r for r in unused if r["name"] == "Readers")
    assert (await client.delete(f"{API}/org/roles/{readers['id']}", headers=headers)).status_code == 200
