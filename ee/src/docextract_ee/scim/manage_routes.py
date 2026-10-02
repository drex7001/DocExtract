"""Settings → Security → SCIM (`/api/internal/org/scim`; owners and admins, `security:manage`, feature `scim`): the
SCIM base URL, bearer tokens (shown once, revocable) and the groups the identity provider pushed, each mappable to a
role (changing a mapping re-applies the role of the group's members at once). Audited."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip
from docextract.auth.permissions import Permission
from docextract.auth.schemas import Done
from docextract.billing.entitlements import entitlements
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id, uuid7
from docextract.orgs.roles import CustomRoleRef, load_custom_role, role_names, role_ref
from docextract_ee.deps import feature_org
from docextract_ee.models import ScimGroup, ScimGroupMember, ScimToken, ScimUser
from docextract_ee.scim.service import new_token, sync_membership

router = APIRouter(prefix="/org/scim", tags=["enterprise"])

Manager = Annotated[OrgContext, Depends(feature_org("scim", Permission.SECURITY_MANAGE))]
MAX_TOKENS = 5


class ScimTokenOut(BaseModel):
    id: str
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None


class ScimGroupOut(BaseModel):
    id: str
    display_name: str
    members: int
    role: Literal["admin", "developer", "reviewer", "custom"] | None
    custom_role: CustomRoleRef | None


class ScimOut(BaseModel):
    base_url: str
    tokens: list[ScimTokenOut]
    groups: list[ScimGroupOut]
    users: int = Field(description="People the identity provider provisioned.")
    active_users: int


class NewScimToken(ScimTokenOut):
    token: str = Field(description="Shown once: give it to the identity provider.")


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class GroupRoleIn(BaseModel):
    role: Literal["admin", "developer", "reviewer", "custom"] | None
    custom_role_id: str | None = None


def _token_out(row: ScimToken) -> ScimTokenOut:
    return ScimTokenOut(
        id=encode_public_id("sct", row.id),
        name=row.name,
        prefix=row.prefix,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
    )


def _decode(prefix: str, value: str, what: str) -> uuid.UUID:
    try:
        return decode_public_id(prefix, value)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", f"{what} not found.") from None


async def _out(session: AsyncSession, org: OrgContext, base_url: str) -> ScimOut:
    tokens = (
        await session.execute(
            select(ScimToken)
            .where(ScimToken.organization_id == org.org_id, ScimToken.revoked_at.is_(None))
            .order_by(ScimToken.created_at)
        )
    ).scalars()
    groups = (
        await session.execute(
            select(ScimGroup, func.count(ScimGroupMember.user_id))
            .outerjoin(ScimGroupMember, ScimGroupMember.group_id == ScimGroup.id)
            .where(ScimGroup.organization_id == org.org_id)
            .group_by(ScimGroup.id)
            .order_by(ScimGroup.display_name)
        )
    ).all()
    names = await role_names(session, {group.custom_role_id for group, _ in groups if group.custom_role_id})
    users, active = (
        await session.execute(
            select(func.count(), func.count().filter(ScimUser.active)).where(ScimUser.organization_id == org.org_id)
        )
    ).one()
    return ScimOut(
        base_url=base_url,
        tokens=[_token_out(row) for row in tokens],
        groups=[
            ScimGroupOut(
                id=encode_public_id("grp", group.id),
                display_name=group.display_name,
                members=int(count),
                role=group.role,  # type: ignore[arg-type]
                custom_role=role_ref(group.custom_role_id, names.get(group.custom_role_id))
                if group.custom_role_id
                else None,
            )
            for group, count in groups
        ],
        users=int(users),
        active_users=int(active),
    )


def _base_url(request: Request) -> str:
    return f"{request.app.state.settings.public_origin}/scim/v2"


@router.get("", operation_id="getScim")
async def get_scim(request: Request, org: Manager) -> ScimOut:
    async with org.session() as session:
        return await _out(session, org, _base_url(request))


@router.post("/tokens", status_code=201, operation_id="createScimToken")
async def create_token(body: TokenIn, request: Request, org: Manager) -> NewScimToken:
    created = new_token()
    async with org.session() as session:
        live = (
            await session.execute(
                select(func.count())
                .select_from(ScimToken)
                .where(ScimToken.organization_id == org.org_id, ScimToken.revoked_at.is_(None))
            )
        ).scalar_one()
        if live >= MAX_TOKENS:
            raise APIError(409, "too_many_tokens", f"At most {MAX_TOKENS} SCIM tokens; revoke one first.")
        row = ScimToken(
            id=uuid7(),
            organization_id=org.org_id,
            name=body.name.strip(),
            prefix=created.prefix,
            token_hash=hashlib.sha256(created.token.encode()).digest(),
            created_by=org.user_id,
            created_at=clock.utcnow(),
        )
        session.add(row)
        await session.flush()
        await record(
            session,
            "scim.token_created",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=row.prefix,
            meta={"name": row.name},
            ip=client_ip(request),
        )
        return NewScimToken(**_token_out(row).model_dump(), token=created.token)


@router.delete("/tokens/{token_id}", operation_id="revokeScimToken")
async def revoke_token(token_id: str, request: Request, org: Manager) -> Done:
    async with org.session() as session:
        row = await session.get(ScimToken, _decode("sct", token_id, "Token"))
        if row is None or row.organization_id != org.org_id or row.revoked_at is not None:
            raise APIError(404, "not_found", "Token not found.")
        row.revoked_at = clock.utcnow()
        await record(
            session,
            "scim.token_revoked",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=row.prefix,
            ip=client_ip(request),
        )
    return Done()


@router.patch("/groups/{group_id}", operation_id="mapScimGroup")
async def map_group(group_id: str, body: GroupRoleIn, request: Request, org: Manager) -> ScimOut:
    """The role the group's members get (null: the group grants none); applied to its members at once."""
    async with org.session() as session:
        group = await session.get(ScimGroup, _decode("grp", group_id, "Group"))
        if group is None or group.organization_id != org.org_id:
            raise APIError(404, "not_found", "Group not found.")
        ent = await entitlements(session, request.app.state.settings, org.org_id)
        custom_role_id = None
        if body.role == "custom":
            ent.require("custom_roles")
            if body.custom_role_id is None:
                raise APIError(400, "invalid_request", "Choose the custom role.", field="custom_role_id")
            custom_role_id = (await load_custom_role(session, org.org_id, body.custom_role_id)).id
        group.role, group.custom_role_id = body.role, custom_role_id
        group.updated_at = clock.utcnow()
        await session.flush()
        members = (
            await session.execute(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == group.id))
        ).scalars()
        for user_id in list(members):
            await sync_membership(session, org.org_id, user_id, ent, ip=client_ip(request))
        await record(
            session,
            "scim.group_mapped",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=group.display_name,
            meta={"role": body.role, "custom_role_id": body.custom_role_id},
            ip=client_ip(request),
        )
        return await _out(session, org, _base_url(request))
