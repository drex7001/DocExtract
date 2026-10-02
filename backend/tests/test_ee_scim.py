"""SCIM 2.0 provisioning (ee/, D-041) with Okta- and Entra ID-shaped requests: tokens, users on verified domains only,
deactivation and deletion remove the membership, groups decide the role, owners are left alone, and the edition gates
it all. Skipped in the community build."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

pytest.importorskip("docextract_ee")

from sqlalchemy import delete, select

from docextract.auth.models import User
from docextract.db.engine import Database
from docextract.orgs.models import Membership
from docextract_ee.models import OrgDomain

from .authutil import API, ClientFactory, create_user
from .dashboardutil import World, make_world

SCIM = "/scim/v2"
USER = "urn:ietf:params:scim:schemas:core:2.0:User"
PATCH = "urn:ietf:params:scim:api:messages:2.0:PatchOp"


async def _setup(make_client: ClientFactory, admin_db: Database) -> tuple[World, str, httpx.AsyncClient, str]:
    world = await make_world(make_client, admin_db, role="owner")
    domain = f"corp-{uuid.uuid4().hex[:8]}.test"
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(
            OrgDomain(
                organization_id=world.org.id,
                domain=domain,
                verification_token="t",
                verified_at=datetime.now(UTC),
                verified_method="operator",
            )
        )
    created = await world.post("/org/scim/tokens", json={"name": "Okta"})
    assert created.status_code == 201, created.text
    token = created.json()["token"]
    idp = await make_client(app=world.app)
    idp.headers["Authorization"] = f"Bearer {token}"
    return world, domain, idp, token


async def _role(admin_db: Database, world: World, email: str) -> str | None:
    async with admin_db.sessionmaker() as session:
        return (
            await session.execute(
                select(Membership.role)
                .join(User, User.id == Membership.user_id)
                .where(Membership.organization_id == world.org.id, User.email == email)
            )
        ).scalar_one_or_none()


def _user(email: str, **extra: Any) -> dict[str, Any]:
    return {
        "schemas": [USER],
        "userName": email,
        "name": {"givenName": "Grace", "familyName": "Hopper"},
        "emails": [{"primary": True, "value": email, "type": "work"}],
        "active": True,
        **extra,
    }


async def test_tokens_and_discovery(make_client: ClientFactory, admin_db: Database, enterprise: object) -> None:
    world, _, idp, _token = await _setup(make_client, admin_db)
    config = await idp.get(f"{SCIM}/ServiceProviderConfig")
    assert config.status_code == 200
    assert config.headers["content-type"].startswith("application/scim+json")
    assert config.json()["patch"]["supported"] is True
    assert (await idp.get(f"{SCIM}/ResourceTypes")).json()["totalResults"] == 2
    assert (await idp.get(f"{SCIM}/Schemas")).status_code == 200

    stranger = await make_client(app=world.app)
    refused = await stranger.get(f"{SCIM}/Users", headers={"Authorization": "Bearer dxscim_nope"})
    assert refused.status_code == 401
    assert refused.json()["schemas"] == ["urn:ietf:params:scim:api:messages:2.0:Error"]

    settings = (await world.get("/org/scim")).json()
    assert settings["base_url"].endswith("/scim/v2")
    token_id = settings["tokens"][0]["id"]
    assert (await world.client.delete(f"{API}/org/scim/tokens/{token_id}", headers=world.headers)).status_code == 200
    assert (await idp.get(f"{SCIM}/Users")).status_code == 401


async def test_okta_style_user_lifecycle(make_client: ClientFactory, admin_db: Database, enterprise: object) -> None:
    world, domain, idp, _ = await _setup(make_client, admin_db)
    email = f"grace@{domain}"
    none = await idp.get(f"{SCIM}/Users", params={"filter": f'userName eq "{email}"'})
    assert none.json()["totalResults"] == 0

    foreign = await idp.post(f"{SCIM}/Users", json=_user("grace@elsewhere.test"))
    assert foreign.status_code == 400
    assert foreign.json()["scimType"] == "invalidValue"

    created = await idp.post(f"{SCIM}/Users", json=_user(email, externalId="00u1"))
    assert created.status_code == 201, created.text
    user = created.json()
    assert (user["userName"], user["active"], user["externalId"], user["displayName"]) == (
        email,
        True,
        "00u1",
        "Grace Hopper",
    )
    assert await _role(admin_db, world, email) == "reviewer"  # the default role
    duplicate = await idp.post(f"{SCIM}/Users", json=_user(email))
    assert duplicate.status_code == 409
    found = await idp.get(f"{SCIM}/Users", params={"filter": f'userName eq "{email}"'})
    assert [r["id"] for r in found.json()["Resources"]] == [user["id"]]

    off = await idp.patch(
        f"{SCIM}/Users/{user['id']}",
        json={"schemas": [PATCH], "Operations": [{"op": "replace", "value": {"active": False}}]},
    )
    assert off.status_code == 200, off.text
    assert off.json()["active"] is False
    assert await _role(admin_db, world, email) is None
    on = await idp.put(f"{SCIM}/Users/{user['id']}", json=_user(email))
    assert on.json()["active"] is True
    assert await _role(admin_db, world, email) == "reviewer"
    renamed = await idp.put(f"{SCIM}/Users/{user['id']}", json=_user(f"other@{domain}"))
    assert renamed.status_code == 400
    assert renamed.json()["scimType"] == "mutability"

    assert (await idp.delete(f"{SCIM}/Users/{user['id']}")).status_code == 204
    assert (await idp.get(f"{SCIM}/Users/{user['id']}")).status_code == 404
    assert await _role(admin_db, world, email) is None


async def test_entra_style_patches_and_groups(
    make_client: ClientFactory, admin_db: Database, enterprise: object
) -> None:
    world, domain, idp, _ = await _setup(make_client, admin_db)
    email = f"alan@{domain}"
    user = (await idp.post(f"{SCIM}/Users", json=_user(email))).json()

    group = await idp.post(
        f"{SCIM}/Groups",
        json={"schemas": ["urn:ietf:params:scim:schemas:core:2.0:Group"], "displayName": "DocExtract Admins"},
    )
    assert group.status_code == 201, group.text
    group_id = group.json()["id"]
    added = await idp.patch(
        f"{SCIM}/Groups/{group_id}",
        json={"schemas": [PATCH], "Operations": [{"op": "Add", "path": "members", "value": [{"value": user["id"]}]}]},
    )
    assert added.status_code == 200, added.text
    assert [m["display"] for m in added.json()["members"]] == [email]
    assert await _role(admin_db, world, email) == "reviewer"  # the group grants nothing until it is mapped

    mapped = await world.client.patch(
        f"{API}/org/scim/groups/{group_id}", json={"role": "admin"}, headers=world.headers
    )
    assert mapped.status_code == 200, mapped.text
    assert mapped.json()["groups"][0]["members"] == 1
    assert await _role(admin_db, world, email) == "admin"

    removed = await idp.patch(
        f"{SCIM}/Groups/{group_id}",
        json={"schemas": [PATCH], "Operations": [{"op": "Remove", "path": f'members[value eq "{user["id"]}"]'}]},
    )
    assert removed.json()["members"] == []
    assert await _role(admin_db, world, email) == "reviewer"

    entra_off = await idp.patch(
        f"{SCIM}/Users/{user['id']}",
        json={"schemas": [PATCH], "Operations": [{"op": "Replace", "path": "active", "value": "False"}]},
    )
    assert entra_off.json()["active"] is False
    assert await _role(admin_db, world, email) is None
    bad_filter = await idp.get(f"{SCIM}/Users", params={"filter": 'name.givenName sw "A"'})
    assert bad_filter.status_code == 400
    assert bad_filter.json()["scimType"] == "invalidFilter"
    assert (await idp.delete(f"{SCIM}/Groups/{group_id}")).status_code == 204


async def test_owners_are_left_alone(make_client: ClientFactory, admin_db: Database, enterprise: object) -> None:
    world, domain, idp, _ = await _setup(make_client, admin_db)
    boss = await create_user(admin_db, email=f"boss@{domain}")
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            delete(Membership).where(Membership.organization_id == world.org.id, Membership.user_id == world.user.id)
        )
        session.add(Membership(organization_id=world.org.id, user_id=boss.id, role="owner"))
    user = (await idp.post(f"{SCIM}/Users", json=_user(boss.email))).json()
    assert await _role(admin_db, world, boss.email) == "owner"
    group = (
        await idp.post(f"{SCIM}/Groups", json={"displayName": "Reviewers", "members": [{"value": user["id"]}]})
    ).json()
    assert group["members"][0]["display"] == boss.email
    # The last owner can't be deprovisioned.
    off = await idp.patch(
        f"{SCIM}/Users/{user['id']}",
        json={"schemas": [PATCH], "Operations": [{"op": "replace", "path": "active", "value": False}]},
    )
    assert off.status_code == 409
    assert await _role(admin_db, world, boss.email) == "owner"


async def test_scim_needs_the_edition(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role="owner")
    assert (await world.post("/org/scim/tokens", json={"name": "x"})).status_code == 403
