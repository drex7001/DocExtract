"""Organization security settings (`/api/internal/org/security`; Appendix D → Settings → Security): require
two-factor authentication for every member (M10). Members without it are refused `403 two_factor_required` in this
organization until they enrol (`auth/deps.py`). Stored in `organizations.settings.security`; changing it needs
`security:manage` and is audited. SSO settings live with the `ee/` routes.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip, require_permission, requires_two_factor
from docextract.auth.models import User
from docextract.auth.permissions import Permission
from docextract.errors import APIError
from docextract.orgs.models import Membership, Organization

router = APIRouter(prefix="/org/security", tags=["organizations"])

Reader = Annotated[OrgContext, Depends(require_permission(Permission.ORG_READ))]
Manager = Annotated[OrgContext, Depends(require_permission(Permission.SECURITY_MANAGE))]


class SecuritySettingsOut(BaseModel):
    require_two_factor: bool
    members_without_two_factor: int = Field(description="Members who would be (or are) refused until they enrol.")


class SecuritySettingsIn(BaseModel):
    require_two_factor: bool


async def _read(org: OrgContext) -> SecuritySettingsOut:
    async with org.session() as session:
        organization = await session.get(Organization, org.org_id)
        assert organization is not None
        missing = (
            await session.execute(
                select(func.count())
                .select_from(Membership)
                .join(User, User.id == Membership.user_id)
                .where(Membership.organization_id == org.org_id, User.totp_enabled_at.is_(None))
            )
        ).scalar_one()
    return SecuritySettingsOut(
        require_two_factor=requires_two_factor(organization.settings), members_without_two_factor=int(missing)
    )


@router.get("", operation_id="getOrgSecurity")
async def get_org_security(org: Reader) -> SecuritySettingsOut:
    return await _read(org)


@router.patch("", operation_id="updateOrgSecurity")
async def update_org_security(body: SecuritySettingsIn, request: Request, org: Manager) -> SecuritySettingsOut:
    if body.require_two_factor and not org.auth.user.totp_enabled:
        raise APIError(
            400,
            "two_factor_needed_first",
            "Turn on two-factor authentication for your own account first, or you'd lock yourself out.",
            field="require_two_factor",
        )
    async with org.session() as session:
        organization = await session.get(Organization, org.org_id, with_for_update=True)
        assert organization is not None
        stored: dict[str, Any] = dict(organization.settings or {})
        if requires_two_factor(stored) != body.require_two_factor:
            stored["security"] = {**dict(stored.get("security") or {}), "require_two_factor": body.require_two_factor}
            organization.settings = stored
            await record(
                session,
                "org.security_updated",
                organization_id=org.org_id,
                actor_user_id=org.user_id,
                meta={"require_two_factor": body.require_two_factor},
                ip=client_ip(request),
            )
    return await _read(org)
