"""An organization that requires two-factor authentication (M10): members without it are refused
`403 two_factor_required` everywhere in that organization except reading it and leaving it; turning the requirement on
needs `security:manage` and 2FA on the actor's own account; it is audited."""

from __future__ import annotations

from sqlalchemy import select, update

from docextract import clock
from docextract.audit.models import AuditLogEntry
from docextract.auth.models import User
from docextract.db.engine import Database

from .authutil import API, ClientFactory, browser, create_org, create_user, login


async def _enable_totp(admin_db: Database, user: User) -> None:
    """Enrolment as the account page would leave it (sessions read the user on every request)."""
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(update(User).where(User.id == user.id).values(totp_enabled_at=clock.utcnow()))


async def test_require_two_factor(make_client: ClientFactory, admin_db: Database) -> None:
    owner, member, reviewer = await create_user(admin_db), await create_user(admin_db), await create_user(admin_db)
    org = await create_org(admin_db, (owner, "owner"), (member, "developer"), (reviewer, "reviewer"))
    headers = {"X-DocExtract-Org": org.slug}
    owner_client, member_client = await browser(make_client), await browser(make_client)
    assert (await login(owner_client, owner.email)).status_code == 200
    assert (await login(member_client, member.email)).status_code == 200
    reviewer_client = await browser(make_client)
    assert (await login(reviewer_client, reviewer.email)).status_code == 200

    settings = (await owner_client.get(f"{API}/org/security", headers=headers)).json()
    assert settings == {"require_two_factor": False, "members_without_two_factor": 3}
    lockout = await owner_client.patch(f"{API}/org/security", json={"require_two_factor": True}, headers=headers)
    assert lockout.status_code == 400
    assert lockout.json()["error"]["code"] == "two_factor_needed_first"
    not_allowed = await reviewer_client.patch(f"{API}/org/security", json={"require_two_factor": True}, headers=headers)
    assert not_allowed.status_code == 403

    await _enable_totp(admin_db, owner)
    turned_on = await owner_client.patch(f"{API}/org/security", json={"require_two_factor": True}, headers=headers)
    assert turned_on.status_code == 200, turned_on.text
    assert turned_on.json() == {"require_two_factor": True, "members_without_two_factor": 2}
    assert (await owner_client.get(f"{API}/org/api-keys", headers=headers)).status_code == 200

    refused = await member_client.get(f"{API}/org/api-keys", headers=headers)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "two_factor_required"
    current = await member_client.get(f"{API}/org", headers=headers)
    assert current.status_code == 200
    assert current.json()["two_factor_required"] is True

    await _enable_totp(admin_db, member)
    assert (await member_client.get(f"{API}/org/api-keys", headers=headers)).status_code == 200
    assert (await member_client.get(f"{API}/org", headers=headers)).json()["two_factor_required"] is False

    # A member who won't enrol can still leave.
    assert (await reviewer_client.post(f"{API}/org/leave", headers=headers)).status_code == 200

    async with admin_db.sessionmaker() as session:
        actions = (
            await session.execute(select(AuditLogEntry.action).where(AuditLogEntry.organization_id == org.id))
        ).scalars()
        assert "org.security_updated" in set(actions)
