"""Verified domains: `/api/internal/org/domains` (owners and admins, `security:manage`; SSO or SCIM in the plan) and the
operator console's manual verification (`/api/internal/admin/orgs/{org_id}/domains`, platform admins). Audited."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from docextract import clock
from docextract.admin.deps import PlatformAdmin
from docextract.admin.tools import operator_record
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip, require_permission
from docextract.auth.permissions import Permission
from docextract.auth.schemas import Done
from docextract.billing.entitlements import entitlements
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id, uuid7
from docextract_ee.domains.service import MAX_DOMAINS, TXT_PREFIX, new_token, normalize_domain, txt_records
from docextract_ee.models import OrgDomain

router = APIRouter(prefix="/org/domains", tags=["enterprise"])
admin_router = APIRouter(prefix="/admin/orgs/{org_id}/domains", tags=["admin"])

PREFIX = "dom"


def identity_feature(permission: Permission) -> Callable[..., Awaitable[OrgContext]]:
    """Domains serve SAML and SCIM: either feature will do."""
    base = require_permission(permission)

    async def dependency(request: Request, org: OrgContext = Depends(base)) -> OrgContext:  # noqa: B008
        async with org.session() as session:
            ent = await entitlements(session, request.app.state.settings, org.org_id)
        if not (ent.has("sso") or ent.has("scim")):
            ent.require("sso")
        return org

    return dependency


Manager = Annotated[OrgContext, Depends(identity_feature(Permission.SECURITY_MANAGE))]


class TxtRecord(BaseModel):
    name: str = Field(description="Where to publish it: the domain itself.")
    type: str = "TXT"
    value: str


class DomainOut(BaseModel):
    id: str
    domain: str
    verified: bool
    verified_at: datetime | None
    method: str | None = Field(description="`dns`, or `operator` (verified by a platform admin).")
    record: TxtRecord


class DomainIn(BaseModel):
    domain: str = Field(min_length=3, max_length=253)


def _out(row: OrgDomain) -> DomainOut:
    return DomainOut(
        id=encode_public_id(PREFIX, row.id),
        domain=row.domain,
        verified=row.verified_at is not None,
        verified_at=row.verified_at,
        method=row.verified_method,
        record=TxtRecord(name=row.domain, value=f"{TXT_PREFIX}{row.verification_token}"),
    )


def _decode(domain_id: str) -> uuid.UUID:
    try:
        return decode_public_id(PREFIX, domain_id)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", "Domain not found.") from None


async def _list(session: object, org_id: uuid.UUID) -> list[DomainOut]:
    rows = await session.execute(  # type: ignore[attr-defined]
        select(OrgDomain).where(OrgDomain.organization_id == org_id).order_by(OrgDomain.domain)
    )
    return [_out(row) for row in rows.scalars()]


@router.get("", operation_id="listDomains")
async def list_domains(org: Manager) -> list[DomainOut]:
    async with org.session() as session:
        return await _list(session, org.org_id)


@router.post("", status_code=201, operation_id="claimDomain")
async def claim_domain(body: DomainIn, request: Request, org: Manager) -> DomainOut:
    """Claim a domain; publish the TXT record shown, then verify."""
    domain = normalize_domain(body.domain)
    try:
        async with org.session() as session:
            count = (
                await session.execute(
                    select(func.count()).select_from(OrgDomain).where(OrgDomain.organization_id == org.org_id)
                )
            ).scalar_one()
            if count >= MAX_DOMAINS:
                raise APIError(409, "too_many_domains", f"An organization can claim at most {MAX_DOMAINS} domains.")
            row = OrgDomain(
                id=uuid7(),
                organization_id=org.org_id,
                domain=domain,
                verification_token=new_token(),
                created_at=clock.utcnow(),
            )
            session.add(row)
            await session.flush()
            await record(
                session,
                "domain.claimed",
                organization_id=org.org_id,
                actor_user_id=org.user_id,
                subject=domain,
                ip=client_ip(request),
            )
            return _out(row)
    except IntegrityError:
        raise APIError(409, "domain_exists", "The organization already claims that domain.", field="domain") from None


@router.post("/{domain_id}/verify", operation_id="verifyDomain")
async def verify_domain(domain_id: str, request: Request, org: Manager) -> DomainOut:
    """Look up the TXT record now."""
    async with org.session() as session:
        row = await session.get(OrgDomain, _decode(domain_id))
        if row is None or row.organization_id != org.org_id:
            raise APIError(404, "not_found", "Domain not found.")
        if row.verified_at is not None:
            return _out(row)
        domain, expected = row.domain, f"{TXT_PREFIX}{row.verification_token}"
    found = expected in await txt_records(domain)
    try:
        async with org.session() as session:
            row = await session.get(OrgDomain, _decode(domain_id), with_for_update=True)
            assert row is not None
            now = clock.utcnow()
            row.last_checked_at = now
            if not found:
                await session.flush()
                result = _out(row)
            else:
                row.verified_at, row.verified_method, row.verified_by = now, "dns", org.user_id
                await session.flush()
                await record(
                    session,
                    "domain.verified",
                    organization_id=org.org_id,
                    actor_user_id=org.user_id,
                    subject=domain,
                    meta={"method": "dns"},
                    ip=client_ip(request),
                )
                result = _out(row)
    except IntegrityError:
        raise APIError(
            409, "domain_taken", "Another organization has already verified this domain. Contact support."
        ) from None
    if not found:
        raise APIError(
            400,
            "domain_not_verified",
            f"No TXT record `{expected}` was found on {domain} yet. DNS changes can take a while to appear.",
        )
    return result


@router.delete("/{domain_id}", operation_id="removeDomain")
async def remove_domain(domain_id: str, request: Request, org: Manager) -> Done:
    async with org.session() as session:
        row = await session.get(OrgDomain, _decode(domain_id))
        if row is None or row.organization_id != org.org_id:
            raise APIError(404, "not_found", "Domain not found.")
        await session.delete(row)
        await record(
            session,
            "domain.removed",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=row.domain,
            ip=client_ip(request),
        )
    return Done()


# ---- the operator console ------------------------------------------------------------------------------


def _org(org_id: str) -> uuid.UUID:
    try:
        return decode_public_id("org", org_id)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", "Organization not found.") from None


@admin_router.get("", operation_id="adminListDomains")
async def admin_list_domains(org_id: str, request: Request, admin: PlatformAdmin) -> list[DomainOut]:
    db: Database = request.app.state.db
    async with tenant_session(db, _org(org_id)) as session:
        return await _list(session, _org(org_id))


@admin_router.post("", operation_id="adminVerifyDomain")
async def admin_verify_domain(org_id: str, body: DomainIn, request: Request, admin: PlatformAdmin) -> DomainOut:
    """Verify a domain for the organization by hand (no DNS record; e.g. an internal domain on a self-hosted instance),
    audited in its log and the operator log."""
    domain = normalize_domain(body.domain)
    organization = _org(org_id)
    db: Database = request.app.state.db
    now = clock.utcnow()
    try:
        async with tenant_session(db, organization) as session:
            row = (
                await session.execute(
                    select(OrgDomain)
                    .where(OrgDomain.organization_id == organization, OrgDomain.domain == domain)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                row = OrgDomain(id=uuid7(), organization_id=organization, domain=domain, verification_token=new_token())
                session.add(row)
            row.verified_at, row.verified_method, row.verified_by = now, "operator", admin.user.id
            await session.flush()
            await operator_record(session, "domain_verified", organization, admin.user, domain=domain)
            return _out(row)
    except IntegrityError:
        raise APIError(409, "domain_taken", "Another organization has already verified this domain.") from None
