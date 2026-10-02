"""Custom role management (`/api/internal/org/roles`, M10; the `custom_roles` feature). Core lists roles and resolves
them for every permission check (`docextract.orgs.roles`); this adds create / edit / delete.

A custom role holds a subset of the permission matrix without the owner-only permissions; nobody gives a role a
permission they don't hold themselves. Editing a role changes what its members may do at once. A role still held by a
member, a pending invitation, the SSO default or a SCIM group can't be deleted (409 `role_in_use`). At most 50 roles.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip
from docextract.auth.permissions import ASSIGNABLE_PERMISSIONS, OWNER_ONLY, Permission, Role, parse_permissions
from docextract.auth.schemas import Done
from docextract.errors import APIError
from docextract.ids import uuid7
from docextract.orgs.models import CustomRole
from docextract.orgs.roles import RolesOut, load_custom_role, roles_out
from docextract_ee.deps import feature_org

router = APIRouter(prefix="/org/roles", tags=["organizations"])

Manager = Annotated[OrgContext, Depends(feature_org("custom_roles", Permission.MEMBERS_MANAGE))]

MAX_ROLES = 50


class RoleIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=300)
    permissions: list[Permission] = Field(max_length=len(Permission))


class RoleUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=300)
    permissions: list[Permission] | None = Field(default=None, max_length=len(Permission))


def _checked(org: OrgContext, permissions: list[Permission]) -> list[str]:
    wanted = frozenset(permissions)
    if wanted & OWNER_ONLY:
        raise APIError(
            400,
            "invalid_request",
            "Custom roles can't delete the organization or manage billing (owners only).",
            field="permissions",
        )
    if org.role is not Role.OWNER and not wanted <= org.granted:
        raise APIError(403, "forbidden", "You can't give a role permissions you don't hold.", field="permissions")
    assert wanted <= ASSIGNABLE_PERMISSIONS
    return sorted(p.value for p in wanted)


def _name(value: str) -> str:
    name = " ".join(value.split())
    if name.lower() in {role.value for role in Role}:
        raise APIError(400, "invalid_request", f"`{name}` is a built-in role name.", field="name")
    return name


@router.post("", status_code=201, operation_id="createRole")
async def create_role(body: RoleIn, request: Request, org: Manager) -> RolesOut:
    permissions = _checked(org, body.permissions)
    try:
        async with org.session() as session:
            count = (
                await session.execute(
                    select(func.count()).select_from(CustomRole).where(CustomRole.organization_id == org.org_id)
                )
            ).scalar_one()
            if count >= MAX_ROLES:
                raise APIError(409, "too_many_roles", f"An organization can have at most {MAX_ROLES} custom roles.")
            role = CustomRole(
                id=uuid7(),
                organization_id=org.org_id,
                name=_name(body.name),
                description=body.description.strip(),
                permissions=permissions,
                created_by=org.user_id,
            )
            session.add(role)
            await session.flush()
            await record(
                session,
                "role.created",
                organization_id=org.org_id,
                actor_user_id=org.user_id,
                subject=role.name,
                meta={"permissions": permissions},
                ip=client_ip(request),
            )
            return await roles_out(session, org.org_id)
    except IntegrityError:
        raise APIError(409, "role_exists", "A role with that name exists.", field="name") from None


@router.patch("/{role_id}", operation_id="updateRole")
async def update_role(role_id: str, body: RoleUpdate, request: Request, org: Manager) -> RolesOut:
    try:
        async with org.session() as session:
            role = await load_custom_role(session, org.org_id, role_id)
            held = parse_permissions(role.permissions)
            if org.role is not Role.OWNER and not held <= org.granted:
                raise APIError(403, "forbidden", "This role holds permissions you don't; only an owner can edit it.")
            changes: dict[str, object] = {}
            if body.name is not None and _name(body.name) != role.name:
                role.name = changes["name"] = _name(body.name)
            if body.description is not None and body.description.strip() != role.description:
                role.description = changes["description"] = body.description.strip()
            if body.permissions is not None:
                permissions = _checked(org, body.permissions)
                if permissions != sorted(p.value for p in held):
                    role.permissions = permissions
                    changes["permissions"] = permissions
            if changes:
                role.updated_at = clock.utcnow()
                await session.flush()
                await record(
                    session,
                    "role.updated",
                    organization_id=org.org_id,
                    actor_user_id=org.user_id,
                    subject=role.name,
                    meta=changes,
                    ip=client_ip(request),
                )
            return await roles_out(session, org.org_id)
    except IntegrityError:
        raise APIError(409, "role_exists", "A role with that name exists.", field="name") from None


@router.delete("/{role_id}", operation_id="deleteRole")
async def delete_role(role_id: str, request: Request, org: Manager) -> Done:
    try:
        async with org.session() as session:
            role = await load_custom_role(session, org.org_id, role_id)
            if org.role is not Role.OWNER and not parse_permissions(role.permissions) <= org.granted:
                raise APIError(403, "forbidden", "This role holds permissions you don't; only an owner can delete it.")
            name = role.name
            await session.delete(role)
            await session.flush()
            await record(
                session,
                "role.deleted",
                organization_id=org.org_id,
                actor_user_id=org.user_id,
                subject=name,
                ip=client_ip(request),
            )
    except IntegrityError:
        raise APIError(
            409,
            "role_in_use",
            "Members, invitations, the SSO default or SCIM groups still use this role. Give them another role first.",
        ) from None
    return Done()
