"""Accounts and memberships an organization's identity provider creates (SAML just-in-time sign-in, SCIM), only for
email addresses on the organization's verified domains (D-041). A verified domain proves the organization controls
the mailbox, so an existing account with that email is linked rather than duplicated, and a new one starts verified
without a password (it signs in through the identity provider; a password can be set by resetting it)."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.service import record
from docextract.auth.models import User
from docextract.auth.service import find_user_id_by_email, new_user, normalize_email
from docextract.billing.entitlements import Entitlements
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.ids import uuid7
from docextract.orgs.models import Membership
from docextract_ee.models import SsoSettings


async def find_or_create_user(db: Database, email: str, name: str | None, *, via: str, ip: str | None) -> uuid.UUID:
    email = normalize_email(email)
    async with db.sessionmaker() as session:
        existing = await find_user_id_by_email(session, email)
    if existing is not None:
        return existing
    user_id = uuid7()
    try:
        async with scoped_session(db, user_id=user_id) as session:
            session.add(
                new_user(
                    user_id,
                    email=email,
                    name=(name or email.split("@", 1)[0])[:200],
                    password_hash=None,
                    verified_at=clock.utcnow(),
                )
            )
            await session.flush()
            await record(
                session, "user.registered", organization_id=None, actor_user_id=user_id, meta={"via": via}, ip=ip
            )
    except IntegrityError:  # registered concurrently
        async with db.sessionmaker() as session:
            found = await find_user_id_by_email(session, email)
        if found is None:
            raise
        return found
    return user_id


async def default_role(session: AsyncSession, org_id: uuid.UUID) -> tuple[str, uuid.UUID | None]:
    """The role new members from the identity provider get (SSO settings; reviewer until set)."""
    row = (await session.execute(select(SsoSettings).where(SsoSettings.organization_id == org_id))).scalar_one_or_none()
    return (row.default_role, row.default_custom_role_id) if row is not None else ("reviewer", None)


async def ensure_membership(
    session: AsyncSession,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    role: str,
    custom_role_id: uuid.UUID | None,
    ent: Entitlements,
    via: str,
    ip: str | None = None,
) -> Membership:
    """The user's membership in the organization (session scoped to both), created with `role` when missing."""
    membership = (
        await session.execute(
            select(Membership).where(Membership.organization_id == org_id, Membership.user_id == user_id)
        )
    ).scalar_one_or_none()
    if membership is not None:
        return membership
    if ent.limit("members") is not None:
        members = (
            await session.execute(
                select(func.count()).select_from(Membership).where(Membership.organization_id == org_id)
            )
        ).scalar_one()
        ent.check_limit("members", members, what="members")
    membership = Membership(organization_id=org_id, user_id=user_id, role=role, custom_role_id=custom_role_id)
    session.add(membership)
    await session.flush()
    email = (await session.execute(select(User.email).where(User.id == user_id))).scalar_one_or_none()
    await record(
        session,
        "member.provisioned",
        organization_id=org_id,
        subject=email,
        meta={"via": via, "role": role},
        ip=ip,
    )
    return membership
