"""SCIM state and roles (D-041). A SCIM user is a DocExtract account on one of the organization's verified domains;
while `active` it is a member. Its role comes from the SCIM groups it belongs to — the highest built-in role mapped to
any of them (admin > developer > reviewer), else a custom role mapped to one (the first by group name), else the
default role of the SSO settings. Owners are never changed by SCIM (their role is the organization's business);
removing the last owner is refused."""

from __future__ import annotations

import secrets
import string
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.auth.permissions import Role
from docextract.billing.entitlements import Entitlements
from docextract.orgs.models import Membership
from docextract.orgs.service import ensure_not_last_owner
from docextract_ee.models import ScimGroup, ScimGroupMember, ScimUser
from docextract_ee.provisioning import default_role, ensure_membership

_BASE62 = string.digits + string.ascii_letters
TOKEN_PREFIX = "dxscim_"  # noqa: S105 - the public prefix of every SCIM token, not a secret
_LOOKUP_CHARS = 10
RANK = {"admin": 3, "developer": 2, "reviewer": 1}


@dataclass(frozen=True)
class NewToken:
    token: str
    prefix: str


def new_token() -> NewToken:
    token = TOKEN_PREFIX + "".join(secrets.choice(_BASE62) for _ in range(40))
    return NewToken(token=token, prefix=token[: len(TOKEN_PREFIX) + _LOOKUP_CHARS])


def token_prefix(token: str) -> str | None:
    if not token.startswith(TOKEN_PREFIX) or len(token) != len(TOKEN_PREFIX) + 40:
        return None
    return token[: len(TOKEN_PREFIX) + _LOOKUP_CHARS]


async def role_for(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> tuple[str, uuid.UUID | None]:
    groups = (
        (
            await session.execute(
                select(ScimGroup)
                .join(ScimGroupMember, ScimGroupMember.group_id == ScimGroup.id)
                .where(
                    ScimGroup.organization_id == org_id, ScimGroupMember.user_id == user_id, ScimGroup.role.is_not(None)
                )
                .order_by(ScimGroup.display_name)
            )
        )
        .scalars()
        .all()
    )
    builtin = [group.role for group in groups if group.role in RANK]
    if builtin:
        return max(builtin, key=lambda role: RANK[role or ""]) or "reviewer", None
    custom = next((group for group in groups if group.role == "custom"), None)
    if custom is not None:
        return "custom", custom.custom_role_id
    return await default_role(session, org_id)


async def sync_membership(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, ent: Entitlements, *, ip: str | None = None
) -> None:
    """Make the membership match the SCIM state: present with the groups' role while active, absent otherwise."""
    state = await session.get(ScimUser, (org_id, user_id))
    membership = (
        await session.execute(
            select(Membership)
            .where(Membership.organization_id == org_id, Membership.user_id == user_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if state is None or not state.active:
        if membership is not None:
            await ensure_not_last_owner(session, org_id, membership)
            await session.delete(membership)
        return
    role, custom_role_id = await role_for(session, org_id, user_id)
    if membership is None:
        await ensure_membership(
            session, org_id, user_id, role=role, custom_role_id=custom_role_id, ent=ent, via="scim", ip=ip
        )
    elif membership.role != Role.OWNER and (membership.role, membership.custom_role_id) != (role, custom_role_id):
        membership.role, membership.custom_role_id = role, custom_role_id


async def forget_user(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> None:
    await session.execute(
        delete(ScimGroupMember).where(ScimGroupMember.organization_id == org_id, ScimGroupMember.user_id == user_id)
    )
    state = await session.get(ScimUser, (org_id, user_id))
    if state is not None:
        await session.delete(state)
