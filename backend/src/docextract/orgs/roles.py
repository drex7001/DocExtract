"""Roles of an organization (`GET /api/internal/org/roles`): the built-in roles with their permissions and the
organization's custom roles (M10). Custom roles are resolved here, in core, so members keep their access when the
Enterprise licence lapses; creating, editing and deleting them is the `ee/` feature `custom_roles`
(`docextract_ee.roles`). Assigning one to a member or an invitation needs the feature too.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.auth.deps import OrgContext, require_permission
from docextract.auth.permissions import (
    ASSIGNABLE_PERMISSIONS,
    BUILTIN_ROLES,
    Permission,
    Role,
    can_grant,
    parse_permissions,
    role_permissions,
)
from docextract.billing.entitlements import Entitlements
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id
from docextract.orgs.models import CustomRole, Invitation, Membership

router = APIRouter(prefix="/org/roles", tags=["organizations"])

Reader = Annotated[OrgContext, Depends(require_permission(Permission.ORG_READ))]

ROLE_PREFIX = "rol"


class CustomRoleRef(BaseModel):
    id: str
    name: str


class BuiltinRoleOut(BaseModel):
    role: Role
    permissions: list[str]


class CustomRoleOut(BaseModel):
    id: str
    name: str
    description: str
    permissions: list[str]
    members: int = Field(description="Members and pending invitations holding the role.")


class RolesOut(BaseModel):
    builtin: list[BuiltinRoleOut]
    custom: list[CustomRoleOut]
    assignable_permissions: list[str] = Field(description="What a custom role may hold (never owner-only ones).")


def role_ref(role_id: uuid.UUID | None, name: str | None) -> CustomRoleRef | None:
    return CustomRoleRef(id=encode_public_id(ROLE_PREFIX, role_id), name=name or "") if role_id else None


def decode_role_id(public_id: str) -> uuid.UUID:
    try:
        return decode_public_id(ROLE_PREFIX, public_id)
    except InvalidPublicIdError:
        raise APIError(404, "role_not_found", "Role not found.", field="custom_role_id") from None


async def load_custom_role(session: AsyncSession, org_id: uuid.UUID, public_id: str) -> CustomRole:
    role = await session.get(CustomRole, decode_role_id(public_id))
    if role is None or role.organization_id != org_id:
        raise APIError(404, "role_not_found", "Role not found.", field="custom_role_id")
    return role


async def resolve_grant(
    session: AsyncSession, org: OrgContext, ent: Entitlements, role: Role, custom_role_id: str | None
) -> tuple[uuid.UUID | None, frozenset[Permission]]:
    """The custom role a grant names (if any) and the permissions it carries; refuses what the caller can't grant."""
    if role is Role.CUSTOM:
        if custom_role_id is None:
            raise APIError(400, "invalid_request", "Choose the custom role.", field="custom_role_id")
        ent.require("custom_roles")
        custom = await load_custom_role(session, org.org_id, custom_role_id)
        target_id: uuid.UUID | None = custom.id
        permissions = role_permissions(role, parse_permissions(custom.permissions))
    else:
        if custom_role_id is not None:
            raise APIError(
                400, "invalid_request", "Only the `custom` role names a custom role.", field="custom_role_id"
            )
        target_id, permissions = None, role_permissions(role)
    if not can_grant(org.role, org.granted, role, permissions):
        raise APIError(
            403,
            "forbidden",
            "Only owners grant the owner role, and nobody grants permissions they don't hold.",
        )
    return target_id, permissions


async def held_permissions(session: AsyncSession, role: str, custom_role_id: uuid.UUID | None) -> frozenset[Permission]:
    """What a member (or an invitation) currently holds."""
    if custom_role_id is None:
        return role_permissions(role)
    stored = (await session.execute(select(CustomRole.permissions).where(CustomRole.id == custom_role_id))).scalar()
    return role_permissions(role, parse_permissions(stored or []))


async def role_names(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await session.execute(select(CustomRole.id, CustomRole.name).where(CustomRole.id.in_(ids)))
    return {row.id: row.name for row in rows}


async def roles_out(session: AsyncSession, org_id: uuid.UUID) -> RolesOut:
    roles = (
        (
            await session.execute(
                select(CustomRole).where(CustomRole.organization_id == org_id).order_by(func.lower(CustomRole.name))
            )
        )
        .scalars()
        .all()
    )
    members = dict(
        (
            await session.execute(
                select(Membership.custom_role_id, func.count())
                .where(Membership.organization_id == org_id, Membership.custom_role_id.is_not(None))
                .group_by(Membership.custom_role_id)
            )
        ).all()
    )
    pending = dict(
        (
            await session.execute(
                select(Invitation.custom_role_id, func.count())
                .where(
                    Invitation.organization_id == org_id,
                    Invitation.custom_role_id.is_not(None),
                    Invitation.accepted_at.is_(None),
                )
                .group_by(Invitation.custom_role_id)
            )
        ).all()
    )
    return RolesOut(
        builtin=[
            BuiltinRoleOut(role=role, permissions=sorted(p.value for p in role_permissions(role)))
            for role in BUILTIN_ROLES
        ],
        custom=[
            CustomRoleOut(
                id=encode_public_id(ROLE_PREFIX, role.id),
                name=role.name,
                description=role.description,
                permissions=sorted(p.value for p in parse_permissions(role.permissions)),
                members=int(members.get(role.id, 0)) + int(pending.get(role.id, 0)),
            )
            for role in roles
        ],
        assignable_permissions=sorted(p.value for p in ASSIGNABLE_PERMISSIONS),
    )


@router.get("", operation_id="listRoles")
async def list_roles(org: Reader) -> RolesOut:
    """Built-in and custom roles with their permissions (role pickers, the roles page)."""
    async with org.session() as session:
        return await roles_out(session, org.org_id)
