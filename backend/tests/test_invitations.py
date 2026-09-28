"""Invitations: create, email, inspect, accept (existing and new users), resend, revoke, expiry."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from docextract.auth.permissions import Role
from docextract.db.engine import Database
from docextract.orgs.models import Membership, Organization

from .authutil import (
    API,
    PASSWORD,
    ClientFactory,
    Mailbox,
    browser,
    create_org,
    create_user,
    freeze_clock,
    login,
    mailbox,
    signed_in,
    unique_email,
)


async def _invite(client: httpx.AsyncClient, slug: str, email: str, role: str = "developer") -> httpx.Response:
    return await client.post(
        f"{API}/org/invitations", json={"email": email, "role": role}, headers={"X-DocExtract-Org": slug}
    )


async def _setup(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> tuple[httpx.AsyncClient, str, Mailbox]:
    box = mailbox(monkeypatch)
    client, owner = await signed_in(make_client, admin_db, name="Olive Owner")
    org = await create_org(admin_db, (owner, Role.OWNER), name="Acme")
    return client, org.slug, box


async def test_invite_new_user_and_accept_with_a_new_account(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_client, slug, box = await _setup(make_client, admin_db, monkeypatch)
    email = unique_email("invitee")
    created = await _invite(owner_client, slug, email.upper(), "reviewer")
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["email"], body["role"], body["expired"]) == (email, "reviewer", False)
    assert body["invited_by"]["name"] == "Olive Owner"

    token = await box.token_for(email, "/invitations/accept")
    invitee = await browser(make_client)
    preview = (await invitee.post(f"{API}/invitations/inspect", json={"token": token})).json()
    assert preview["organization_name"] == "Acme"
    assert (preview["email"], preview["role"], preview["account_exists"]) == (email, "reviewer", False)
    assert preview["invited_by"] == "Olive Owner"

    accepted = await invitee.post(
        f"{API}/invitations/accept-new", json={"token": token, "name": "Ivy", "password": PASSWORD}
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["organization"]["slug"] == slug
    assert accepted.json()["user"]["email_verified"] is True  # the link proved the address
    me = await invitee.get(f"{API}/org", headers={"X-DocExtract-Org": slug})
    assert me.json()["role"] == "reviewer"

    again = await invitee.post(f"{API}/invitations/inspect", json={"token": token})
    assert again.json()["error"]["code"] == "invalid_token"
    pending = (await owner_client.get(f"{API}/org/invitations", headers={"X-DocExtract-Org": slug})).json()
    assert pending == []


async def test_existing_user_accepts_only_with_the_invited_email(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_client, slug, box = await _setup(make_client, admin_db, monkeypatch)
    invitee = await create_user(admin_db)
    await _invite(owner_client, slug, invitee.email)
    token = await box.token_for(invitee.email, "/invitations/accept")

    anonymous = await browser(make_client)
    preview = (await anonymous.post(f"{API}/invitations/inspect", json={"token": token})).json()
    assert preview["account_exists"] is True
    new_account = await anonymous.post(
        f"{API}/invitations/accept-new", json={"token": token, "name": "X", "password": PASSWORD}
    )
    assert new_account.json()["error"]["code"] == "account_exists"
    assert (await anonymous.post(f"{API}/invitations/accept", json={"token": token})).status_code == 401

    someone_else, _ = await signed_in(make_client, admin_db)
    mismatch = await someone_else.post(f"{API}/invitations/accept", json={"token": token})
    assert mismatch.status_code == 403
    assert mismatch.json()["error"]["code"] == "email_mismatch"

    right = await browser(make_client)
    await login(right, invitee.email)
    accepted = await right.post(f"{API}/invitations/accept", json={"token": token})
    assert accepted.status_code == 200
    assert accepted.json()["organization"]["role"] == "developer"
    assert slug in [org["slug"] for org in (await right.get(f"{API}/orgs")).json()]


async def test_invitation_rules(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_client, slug, _ = await _setup(make_client, admin_db, monkeypatch)
    member = await create_user(admin_db)
    admin = await create_user(admin_db)
    org_members = await owner_client.get(f"{API}/org/members", headers={"X-DocExtract-Org": slug})
    assert org_members.status_code == 200
    async with admin_db.sessionmaker() as session, session.begin():
        org_id = (await session.execute(select(Organization.id).where(Organization.slug == slug))).scalar_one()
        session.add_all(
            [
                Membership(organization_id=org_id, user_id=member.id, role="developer"),
                Membership(organization_id=org_id, user_id=admin.id, role="admin"),
            ]
        )

    assert (await _invite(owner_client, slug, member.email)).json()["error"]["code"] == "already_member"
    email = unique_email()
    assert (await _invite(owner_client, slug, email)).status_code == 201
    assert (await _invite(owner_client, slug, email)).json()["error"]["code"] == "invitation_exists"
    assert (await _invite(owner_client, slug, "not-an-email")).json()["error"]["code"] == "invalid_email"

    admin_client = await browser(make_client)
    await login(admin_client, admin.email)
    assert (await _invite(admin_client, slug, unique_email(), "owner")).status_code == 403
    assert (await _invite(admin_client, slug, unique_email(), "admin")).status_code == 201
    developer_client = await browser(make_client)
    await login(developer_client, member.email)
    assert (await _invite(developer_client, slug, unique_email())).status_code == 403


async def test_resend_rotates_the_link_and_revoke_kills_it(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_client, slug, box = await _setup(make_client, admin_db, monkeypatch)
    headers = {"X-DocExtract-Org": slug}
    email = unique_email()
    invitation_id = (await _invite(owner_client, slug, email)).json()["id"]
    first = await box.token_for(email, "/invitations/accept")
    resent = await owner_client.post(f"{API}/org/invitations/{invitation_id}/resend", headers=headers)
    assert resent.status_code == 200
    second = await box.token_for(email, "/invitations/accept")
    assert first != second

    anonymous = await browser(make_client)
    assert (await anonymous.post(f"{API}/invitations/inspect", json={"token": first})).status_code == 400
    assert (await anonymous.post(f"{API}/invitations/inspect", json={"token": second})).status_code == 200

    assert (await owner_client.delete(f"{API}/org/invitations/{invitation_id}", headers=headers)).status_code == 200
    assert (await anonymous.post(f"{API}/invitations/inspect", json={"token": second})).status_code == 400
    assert (await owner_client.delete(f"{API}/org/invitations/{invitation_id}", headers=headers)).status_code == 404


async def test_expired_invitations(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner_client, slug, box = await _setup(make_client, admin_db, monkeypatch)
    email = unique_email()
    await _invite(owner_client, slug, email)
    token = await box.token_for(email, "/invitations/accept")
    owner_email = (await owner_client.get(f"{API}/me")).json()["email"]
    frozen = freeze_clock(monkeypatch)
    frozen.advance(days=7, seconds=1)
    anonymous = await browser(make_client)
    expired = await anonymous.post(f"{API}/invitations/inspect", json={"token": token})
    assert expired.json()["error"]["code"] == "invalid_token"
    assert (await login(owner_client, owner_email)).status_code == 200  # the old session idled out
    listed = (await owner_client.get(f"{API}/org/invitations", headers={"X-DocExtract-Org": slug})).json()
    assert listed[0]["expired"] is True
    assert (await _invite(owner_client, slug, email)).status_code == 201  # an expired invitation is replaced


async def test_invalid_tokens(make_client: ClientFactory) -> None:
    client = await browser(make_client)
    for path in ("inspect", "accept-new"):
        response = await client.post(
            f"{API}/invitations/{path}", json={"token": "nope", "name": "X", "password": PASSWORD}
        )
        assert response.json()["error"]["code"] == "invalid_token", path
