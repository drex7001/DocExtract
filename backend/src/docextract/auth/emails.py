"""Account and invitation emails, sent from `email` queue tasks. Each function mints its link token,
commits the token's hash, then sends — a failed send is retried with a fresh token (D-024)."""

from __future__ import annotations

import uuid
from datetime import timedelta

from docextract import clock
from docextract.auth.models import User, UserToken
from docextract.db.rls import scoped_session, tenant_session
from docextract.email import messages
from docextract.orgs.models import Invitation, Organization
from docextract.queue.resources import WorkerResources
from docextract.security.tokens import random_token, token_hash

VERIFY_EMAIL_TTL = timedelta(hours=48)
RESET_PASSWORD_TTL = timedelta(hours=1)
INVITATION_TTL = timedelta(days=7)


async def send_verification(res: WorkerResources, user_id: uuid.UUID) -> bool:
    token = random_token()
    async with scoped_session(res.db, user_id=user_id) as session:
        user = await session.get(User, user_id)
        if user is None or user.email_verified_at is not None:
            return False
        session.add(
            UserToken(
                user_id=user_id,
                purpose="verify_email",
                token_hash=token_hash(token),
                expires_at=clock.utcnow() + VERIFY_EMAIL_TTL,
            )
        )
        to, name = user.email, user.name
    await res.email.send(messages.verify_email(res.settings, to=to, name=name, token=token))
    return True


async def send_password_reset(res: WorkerResources, user_id: uuid.UUID) -> bool:
    token = random_token()
    async with scoped_session(res.db, user_id=user_id) as session:
        user = await session.get(User, user_id)
        if user is None:
            return False
        session.add(
            UserToken(
                user_id=user_id,
                purpose="reset_password",
                token_hash=token_hash(token),
                expires_at=clock.utcnow() + RESET_PASSWORD_TTL,
            )
        )
        to, name = user.email, user.name
    await res.email.send(messages.password_reset(res.settings, to=to, name=name, token=token))
    return True


async def send_account_exists(res: WorkerResources, user_id: uuid.UUID) -> bool:
    async with scoped_session(res.db, user_id=user_id) as session:
        user = await session.get(User, user_id)
        if user is None:
            return False
        to, name = user.email, user.name
    await res.email.send(messages.account_exists(res.settings, to=to, name=name))
    return True


async def send_invitation(res: WorkerResources, org_id: uuid.UUID, invitation_id: uuid.UUID) -> bool:
    token = random_token()
    async with tenant_session(res.db, org_id) as session:
        invitation = await session.get(Invitation, invitation_id)
        if invitation is None or invitation.accepted_at is not None or invitation.expires_at <= clock.utcnow():
            return False
        invitation.token_hash = token_hash(token)
        organization = await session.get(Organization, org_id)
        inviter = await session.get(User, invitation.invited_by) if invitation.invited_by else None
        assert organization is not None
        message = messages.invitation(
            res.settings,
            to=invitation.email,
            organization=organization.name,
            inviter=(inviter.name or inviter.email) if inviter else None,
            role=invitation.role,
            token=token,
        )
    await res.email.send(message)
    return True
