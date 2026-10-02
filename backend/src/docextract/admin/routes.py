"""`/api/internal/admin` (§15.2): the operator console's API, for platform admins only (others get 404). Reads
across organizations use the admin role (`admin/deps.py`); every change is audited (`admin/tools.py`)."""

from __future__ import annotations

import datetime as dt
import uuid
from contextlib import suppress
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, func, or_, select

from docextract import clock
from docextract.admin import metrics, tools
from docextract.admin.deps import AdminDb, PlatformAdmin
from docextract.analytics.models import UsageDaily
from docextract.auth.schemas import Done
from docextract.billing import ledger
from docextract.billing.models import Plan, Subscription
from docextract.billing.service import BillingService
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.errors import APIError
from docextract.extractions.models import Extraction
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id
from docextract.orgs.models import Organization

router = APIRouter(prefix="/admin", tags=["admin"])


def _org_id(public_id: str) -> uuid.UUID:
    try:
        return decode_public_id("org", public_id)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", "Organization not found.") from None


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


@router.get("/business", operation_id="getAdminBusiness")
async def get_business(request: Request, admin: PlatformAdmin, db: AdminDb) -> metrics.Business:
    billing: BillingService = request.app.state.billing
    discounts = {key: addon.discount_percent for key, addon in billing.addons.items()}
    async with db.sessionmaker() as session:
        return await metrics.business(session, clock.utcnow(), discounts)


@router.get("/operations", operation_id="getAdminOperations")
async def get_operations(admin: PlatformAdmin, db: AdminDb) -> metrics.Operations:
    async with db.sessionmaker() as session:
        return await metrics.operations(session, clock.utcnow())


# ---- organizations --------------------------------------------------------------------------------------


class OrgRow(BaseModel):
    id: str
    name: str
    slug: str
    plan: str
    members: int
    pages_30d: int
    created_at: dt.datetime


@router.get("/orgs", operation_id="listAdminOrgs")
async def list_orgs(
    admin: PlatformAdmin,
    db: AdminDb,
    q: Annotated[str | None, Query(max_length=100, description="Part of the name or slug, or an `org_…` id.")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[OrgRow]:
    query = (
        select(Organization, Plan.key)
        .outerjoin(Plan, Plan.id == Organization.plan_id)
        .order_by(Organization.created_at.desc())
        .limit(limit)
    )
    if q:
        term = q.strip()
        conditions: list[ColumnElement[bool]] = [
            Organization.name.ilike(f"%{term}%"),
            Organization.slug.ilike(f"%{term}%"),
        ]
        with suppress(InvalidPublicIdError):
            conditions.append(Organization.id == decode_public_id("org", term))
        query = query.where(or_(*conditions))
    since = clock.utcnow().date() - dt.timedelta(days=30)
    async with db.sessionmaker() as session:
        rows = (await session.execute(query)).all()
        ids = [org.id for org, _ in rows]
        members = await tools.count_members(session, ids)
        pages = dict(
            (
                await session.execute(
                    select(UsageDaily.organization_id, func.sum(UsageDaily.pages))
                    .where(UsageDaily.organization_id.in_(ids or [None]), UsageDaily.date >= since)
                    .group_by(UsageDaily.organization_id)
                )
            ).all()
        )
    return [
        OrgRow(
            id=encode_public_id("org", org.id),
            name=org.name,
            slug=org.slug,
            plan=plan_key or "free",
            members=members.get(org.id, 0),
            pages_30d=int(pages.get(org.id) or 0),
            created_at=org.created_at,
        )
        for org, plan_key in rows
    ]


class AdminSubscription(BaseModel):
    provider: str
    status: str
    interval: str
    plan: str
    scheduled_plan: str | None
    current_period_end: dt.datetime | None
    cancel_at_period_end: bool


class AdminLot(BaseModel):
    kind: str
    pages: int
    remaining: int
    expires_at: dt.datetime | None
    note: str | None


class FailedDocument(BaseModel):
    id: str
    failure_code: str | None
    template: str
    completed_at: dt.datetime | None


class OrgDetail(OrgRow):
    plan_overrides: dict[str, Any]
    subscription: AdminSubscription | None
    billing: bool = Field(description="The instance has billing (credits below are meaningful).")
    balance: int | None
    lots: list[AdminLot]
    documents_30d: int
    llm_cost_30d_usd: Decimal
    failed_recently: list[FailedDocument] = Field(description="Failed in the last 7 days, newest first (≤ 50).")
    available_plans: list[str] = Field(description="Every active plan key, for the plan override.")


@router.get("/orgs/{org_id}", operation_id="getAdminOrg")
async def get_org(org_id: str, request: Request, admin: PlatformAdmin, db: AdminDb) -> OrgDetail:
    org_uuid = _org_id(org_id)
    now = clock.utcnow()
    since = now.date() - dt.timedelta(days=30)
    async with db.sessionmaker() as session:
        row = (
            await session.execute(
                select(Organization, Plan.key)
                .outerjoin(Plan, Plan.id == Organization.plan_id)
                .where(Organization.id == org_uuid)
            )
        ).one_or_none()
        if row is None:
            raise APIError(404, "not_found", "Organization not found.")
        org, plan_key = row
        members = (await tools.count_members(session, [org.id])).get(org.id, 0)
        documents, pages, cost = (
            await session.execute(
                select(
                    func.coalesce(func.sum(UsageDaily.documents), 0),
                    func.coalesce(func.sum(UsageDaily.pages), 0),
                    func.coalesce(func.sum(metrics.PLATFORM_LLM_COST), 0),
                ).where(UsageDaily.organization_id == org.id, UsageDaily.date >= since)
            )
        ).one()
        sub = (
            await session.execute(
                select(Subscription)
                .where(Subscription.organization_id == org.id, Subscription.status != "canceled")
                .order_by(Subscription.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        plan_keys = dict((await session.execute(select(Plan.id, Plan.key))).all())
        available = list((await session.execute(select(Plan.key).where(Plan.active).order_by(Plan.tier))).scalars())
        failed = (
            await session.execute(
                select(Extraction)
                .where(
                    Extraction.organization_id == org.id,
                    Extraction.status == "failed",
                    Extraction.deleted_at.is_(None),
                    Extraction.completed_at >= now - dt.timedelta(days=7),
                )
                .order_by(Extraction.completed_at.desc())
                .limit(50)
            )
        ).scalars()
        failed_docs = [
            FailedDocument(
                id=encode_public_id("ext", extraction.id),
                failure_code=extraction.failure_code,
                template=extraction.template_key,
                completed_at=extraction.completed_at,
            )
            for extraction in failed
        ]
    billing = _settings(request).billing_enabled
    balance: int | None = None
    lots: list[AdminLot] = []
    if billing:
        async with tenant_session(_db(request), org.id) as tenant:
            balance = await ledger.balance(tenant, org.id, now)
            lots = [
                AdminLot(
                    kind=lot.entry_type,
                    pages=lot.pages,
                    remaining=lot.remaining,
                    expires_at=lot.expires_at,
                    note=lot.note,
                )
                for lot in await ledger.lots(tenant, org.id, now)
                if lot.usable(now) and lot.remaining > 0
            ]
    return OrgDetail(
        id=encode_public_id("org", org.id),
        name=org.name,
        slug=org.slug,
        plan=plan_key or "free",
        members=members,
        pages_30d=int(pages),
        created_at=org.created_at,
        plan_overrides=org.plan_overrides or {},
        subscription=AdminSubscription(
            provider=sub.provider,
            status=sub.status,
            interval=sub.billing_interval,
            plan=plan_keys.get(sub.plan_id, "?"),
            scheduled_plan=plan_keys.get(sub.scheduled_plan_id) if sub.scheduled_plan_id else None,
            current_period_end=sub.current_period_end,
            cancel_at_period_end=sub.cancel_at_period_end,
        )
        if sub is not None
        else None,
        billing=billing,
        balance=balance,
        lots=lots,
        documents_30d=int(documents),
        llm_cost_30d_usd=Decimal(cost),
        failed_recently=failed_docs,
        available_plans=available,
    )


# ---- tools ------------------------------------------------------------------------------------------------


class Impersonation(BaseModel):
    slug: str
    expires_at: dt.datetime


@router.post("/orgs/{org_id}/impersonate", operation_id="startImpersonation")
async def impersonate(org_id: str, request: Request, admin: PlatformAdmin) -> Impersonation:
    """View the organization's dashboard read-only from this browser for an hour (audited in its log)."""
    slug, expires = await tools.start_impersonation(
        _db(request), admin.user, admin.session_id, _org_id(org_id), clock.utcnow()
    )
    return Impersonation(slug=slug, expires_at=expires)


@router.delete("/impersonation", operation_id="stopImpersonation")
async def stop_impersonating(request: Request, admin: PlatformAdmin) -> Done:
    await tools.stop_impersonation(_db(request), admin.user, admin.session_id)
    return Done()


class Balance(BaseModel):
    balance: int


@router.post("/orgs/{org_id}/credits", operation_id="adjustCredits")
async def adjust_credits(org_id: str, body: tools.CreditAdjustment, request: Request, admin: PlatformAdmin) -> Balance:
    """Add or take page credits (an `adjust` ledger entry, audited in the organization's log)."""
    if not _settings(request).billing_enabled:
        raise APIError(404, "not_found", "Billing is not enabled on this instance.")
    balance = await tools.adjust_credits(_db(request), admin.user, _org_id(org_id), body, clock.utcnow())
    return Balance(balance=balance)


@router.put("/orgs/{org_id}/plan", operation_id="setOrgPlan")
async def set_plan(org_id: str, body: tools.PlanOverride, request: Request, admin: PlatformAdmin) -> Done:
    """Set the organization's plan and its overrides (audited)."""
    org_uuid = _org_id(org_id)
    await tools.set_plan(_db(request), admin.user, org_uuid, body, clock.utcnow())
    request.app.state.entitlements_cache.forget(org_uuid)
    return Done()


@router.post("/orgs/{org_id}/requeue", operation_id="requeueOrgFailures")
async def requeue_org(
    org_id: str, body: tools.RequeueIn, request: Request, admin: PlatformAdmin, db: AdminDb
) -> tools.RequeueResult:
    """Process the organization's failed documents again (each as a new run; audited)."""
    return await _requeue(request, admin, db, _org_id(org_id), body)


@router.post("/requeue", operation_id="requeueFailures")
async def requeue_all(
    body: tools.RequeueIn, request: Request, admin: PlatformAdmin, db: AdminDb
) -> tools.RequeueResult:
    """Every organization's failed documents (e.g. `provider_unavailable` after an outage); `failure_code` is
    required here."""
    if not body.failure_code:
        raise APIError(400, "invalid_request", "Choose the failure code to re-queue.", field="failure_code")
    return await _requeue(request, admin, db, None, body)


async def _requeue(
    request: Request, admin: Any, db: Database, org_id: uuid.UUID | None, body: tools.RequeueIn
) -> tools.RequeueResult:
    now = clock.utcnow()
    async with db.sessionmaker() as session:
        candidates = await tools.failed_candidates(session, org_id, body, now)
    return await tools.requeue(
        _db(request), request.app.state.job_queue, request.app.state.credits, admin.user, candidates, now
    )


@router.post("/providers/force", operation_id="forceProvider")
async def force_provider(body: tools.ForceOpenIn, request: Request, admin: PlatformAdmin) -> Done:
    """The kill-switch: keep a (provider, model) breaker open — skipped in every route — until released."""
    await tools.force_breaker(_db(request), admin.user, body, clock.utcnow())
    return Done()


class OperatorLog(BaseModel):
    items: list[tools.OperatorAction]
    next_cursor: str | None


@router.get("/log", operation_id="listOperatorLog")
async def operator_log(
    admin: PlatformAdmin,
    db: AdminDb,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> OperatorLog:
    """Every operator action, newest first."""
    before = None
    if cursor:
        try:
            before = decode_public_id("aud", cursor)
        except InvalidPublicIdError:
            raise APIError(400, "invalid_request", "Invalid cursor.") from None
    async with db.sessionmaker() as session:
        items = await tools.operator_log(session, before, limit + 1)
    return OperatorLog(items=items[:limit], next_cursor=items[limit - 1].id if len(items) > limit else None)
