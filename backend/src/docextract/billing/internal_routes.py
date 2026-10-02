"""The dashboard's billing page (`/api/internal/org/billing`, Appendix D → Billing): plan, subscription, credit
balance and lots, the ledger, and the actions — checkout, top-up, change plan, cancel / resume, the provider's
portal. Reading needs `billing:read` (owners and admins), acting `billing:manage` (owners, D-024). 404 when
the instance has no billing. Money is sent as decimal strings (D-017).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.auth.deps import OrgContext, app_settings, require_permission
from docextract.auth.permissions import Permission
from docextract.billing import ledger
from docextract.billing.entitlements import Entitlements, entitlements
from docextract.billing.models import CreditEntry, Plan, Subscription
from docextract.billing.plans import LIMIT_NAMES, Interval, load_catalog
from docextract.billing.service import BillingService, OrgRef
from docextract.config import Settings
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id

router = APIRouter(prefix="/org/billing", tags=["billing"])

Reader = Annotated[OrgContext, Depends(require_permission(Permission.BILLING_READ))]
Manager = Annotated[OrgContext, Depends(require_permission(Permission.BILLING_MANAGE))]
AppSettings = Annotated[Settings, Depends(app_settings)]


class PlanLimitsOut(BaseModel):
    members: int | None
    custom_templates: int | None
    retention_days: int | None
    concurrency: int | None
    requests_per_min: int | None
    uploads_per_min: int | None


class PlanOut(BaseModel):
    key: str
    name: str
    tier: int
    monthly_price_usd: Decimal
    annual_price_usd: Decimal | None
    included_pages: int
    topup_pages: int | None
    topup_price_usd: Decimal | None
    features: list[str]
    limits: PlanLimitsOut
    monthly: bool = Field(description="Can be bought monthly here.")
    annual: bool = Field(description="Can be bought annually here.")


class SubscriptionOut(BaseModel):
    status: str
    interval: Interval
    plan: str
    scheduled_plan: str | None = Field(description="A downgrade that starts at the next renewal.")
    current_period_start: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool


class LotOut(BaseModel):
    kind: Literal["grant", "topup", "adjust"]
    pages: int
    remaining: int
    expires_at: datetime | None
    note: str | None
    created_at: datetime


class CreditsOut(BaseModel):
    balance: int = Field(description="Pages that can still be used.")
    period_start: datetime
    period_end: datetime
    included_pages: int
    used_pages: int = Field(description="Pages charged in the current credit period.")
    lots: list[LotOut] = Field(description="Credits with pages left, the soonest to expire first.")


class EntitlementsOut(BaseModel):
    plan: str
    plan_name: str
    features: list[str]
    limits: PlanLimitsOut


class AddonOut(BaseModel):
    key: str
    name: str
    discount_percent: Decimal
    active: bool
    available: bool = Field(description="Can be turned on now (an active self-serve subscription).")


class BillingOut(BaseModel):
    provider: str
    plan: EntitlementsOut
    subscription: SubscriptionOut | None
    credits: CreditsOut
    plans: list[PlanOut] = Field(description="Plans that can be bought here, cheapest first.")
    addons: list[AddonOut] = Field(default_factory=list, description="Subscription add-ons (M10).")


def _limits(values: dict[str, int | None]) -> PlanLimitsOut:
    return PlanLimitsOut(**{name: values.get(name) for name in LIMIT_NAMES})


def entitlements_out(ent: Entitlements) -> EntitlementsOut:
    return EntitlementsOut(
        plan=ent.plan_key or "unlimited",
        plan_name=ent.plan_name,
        features=sorted(ent.features),
        limits=_limits(ent.limits),
    )


def _billing(request: Request) -> BillingService:
    billing: BillingService = request.app.state.billing
    billing.require()
    return billing


def _ref(org: OrgContext) -> OrgRef:
    return OrgRef(org.org_id, org.slug, org.name, org.auth.user.email, org.user_id)


async def _state(session: AsyncSession, billing: BillingService, org: OrgContext, settings: Settings) -> BillingOut:
    provider = billing.require()
    now = clock.utcnow()
    catalog = await load_catalog(session)
    usage = await ledger.LedgerCredits().usage(session, org_id=org.org_id, now=now)
    period = await ledger.current_period(session, org.org_id, now)
    ent = await entitlements(session, settings, org.org_id)
    sub = await ledger.current_subscription(session, org.org_id)
    lots = [
        LotOut(
            kind=lot.entry_type,  # type: ignore[arg-type]
            pages=lot.pages,
            remaining=lot.remaining,
            expires_at=lot.expires_at,
            note=lot.note,
            created_at=lot.created_at,
        )
        for lot in await ledger.lots(session, org.org_id, now)
        if lot.usable(now) and lot.remaining > 0
    ]

    def plan_out(plan: Plan) -> PlanOut:
        return PlanOut(
            key=plan.key,
            name=plan.name,
            tier=plan.tier,
            monthly_price_usd=plan.monthly_price_usd,
            annual_price_usd=plan.annual_price_usd,
            included_pages=plan.included_pages,
            topup_pages=plan.topup_pages,
            topup_price_usd=plan.topup_price_usd,
            features=list(plan.features),
            limits=_limits(plan.limits),
            monthly=provider.price_id(plan, "month") is not None,
            annual=provider.price_id(plan, "year") is not None,
        )

    return BillingOut(
        provider=provider.name,
        plan=entitlements_out(ent),
        subscription=_subscription_out(sub, catalog.by_id) if sub is not None else None,
        credits=CreditsOut(
            balance=usage.credits_remaining or 0,
            period_start=period.start,
            period_end=period.end,
            included_pages=period.included_pages,
            used_pages=usage.pages_used,
            lots=lots,
        ),
        plans=[plan_out(plan) for plan in catalog.self_serve()],
        addons=[
            AddonOut(
                key=key,
                name=addon.name,
                discount_percent=addon.discount_percent,
                active=sub is not None and key in (sub.addons or ()),
                available=sub is not None
                and sub.status in ledger.GRANTING_STATUSES
                and catalog.by_id[sub.plan_id].self_serve
                and provider.sells_addon(key),
            )
            for key, addon in billing.addons.items()
        ],
    )


def _subscription_out(sub: Subscription, plans: dict[object, Plan]) -> SubscriptionOut:
    return SubscriptionOut(
        status=sub.status,
        interval="year" if sub.billing_interval == "year" else "month",
        plan=plans[sub.plan_id].key,
        scheduled_plan=plans[sub.scheduled_plan_id].key if sub.scheduled_plan_id else None,
        current_period_start=sub.current_period_start,
        current_period_end=sub.current_period_end,
        cancel_at_period_end=sub.cancel_at_period_end,
    )


@router.get("", operation_id="getBilling")
async def get_billing(request: Request, org: Reader, settings: AppSettings) -> BillingOut:
    billing = _billing(request)
    async with org.session() as session:
        return await _state(session, billing, org, settings)


class LedgerEntryOut(BaseModel):
    id: str
    type: str
    pages: int
    document_id: str | None = Field(description="The document the pages were for (`ext_…`).")
    run: int | None
    template_test_id: str | None
    reference: str | None
    note: str | None
    expires_at: datetime | None
    created_at: datetime


class LedgerPage(BaseModel):
    items: list[LedgerEntryOut]
    next_cursor: str | None


@router.get("/ledger", operation_id="listCreditLedger")
async def list_ledger(
    request: Request,
    org: Reader,
    cursor: Annotated[str | None, Query(description="`next_cursor` of the previous page")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> LedgerPage:
    """Every credit entry, newest first."""
    _billing(request)
    query = (
        select(CreditEntry)
        .where(CreditEntry.organization_id == org.org_id)
        .order_by(CreditEntry.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        try:
            query = query.where(CreditEntry.id < decode_public_id("cre", cursor))
        except InvalidPublicIdError:
            raise APIError(400, "invalid_request", "Invalid cursor.") from None
    async with org.session() as session:
        rows = list((await session.execute(query)).scalars())
    items = [
        LedgerEntryOut(
            id=encode_public_id("cre", row.id),
            type=row.entry_type,
            pages=row.pages,
            document_id=encode_public_id("ext", row.extraction_id) if row.extraction_id else None,
            run=row.run,
            template_test_id=encode_public_id("tst", row.template_test_id) if row.template_test_id else None,
            reference=row.reference,
            note=row.note,
            expires_at=row.expires_at,
            created_at=row.created_at,
        )
        for row in rows[:limit]
    ]
    return LedgerPage(items=items, next_cursor=items[-1].id if len(rows) > limit else None)


class PlanChoice(BaseModel):
    plan: str = Field(max_length=32)
    interval: Interval = "month"


class RedirectOut(BaseModel):
    url: str


@router.post("/checkout", operation_id="startCheckout")
async def start_checkout(body: PlanChoice, request: Request, org: Manager) -> RedirectOut:
    """A checkout for a first subscription; the plan applies once the provider confirms the payment."""
    billing = _billing(request)
    async with org.session() as session:
        return RedirectOut(url=await billing.checkout(session, _ref(org), body.plan, body.interval))


@router.post("/topup", operation_id="startTopup")
async def start_topup(request: Request, org: Manager) -> RedirectOut:
    """A checkout for the current plan's top-up pack."""
    billing = _billing(request)
    async with org.session() as session:
        return RedirectOut(url=await billing.topup(session, _ref(org)))


@router.post("/portal", operation_id="openBillingPortal")
async def open_portal(request: Request, org: Manager) -> RedirectOut:
    """The provider's customer portal: payment method and invoices."""
    billing = _billing(request)
    async with org.session() as session:
        return RedirectOut(url=await billing.portal(session, _ref(org)))


@router.post("/change-plan", operation_id="changePlan")
async def change_plan(body: PlanChoice, request: Request, org: Manager, settings: AppSettings) -> BillingOut:
    """Upgrades apply at once (charged prorated); downgrades at the next renewal (D-037)."""
    billing = _billing(request)
    async with org.session() as session:
        await billing.change_plan(session, _ref(org), body.plan, body.interval)
        request.app.state.entitlements_cache.forget(org.org_id)
        return await _state(session, billing, org, settings)


class AddonChoice(BaseModel):
    enabled: bool


@router.post("/addons/{addon}", operation_id="setBillingAddon")
async def set_addon(addon: str, body: AddonChoice, request: Request, org: Manager, settings: AppSettings) -> BillingOut:
    """Turn an add-on on or off. `byo_llm`: documents are then processed only with the organization's own LLM keys,
    and the plan and top-ups cost less from the next renewal."""
    billing = _billing(request)
    async with org.session() as session:
        await billing.set_addon(session, _ref(org), addon, enabled=body.enabled)
        request.app.state.entitlements_cache.forget(org.org_id)
        return await _state(session, billing, org, settings)


@router.post("/cancel", operation_id="cancelSubscription")
async def cancel_subscription(request: Request, org: Manager, settings: AppSettings) -> BillingOut:
    """Cancel at the end of the current period; the organization then returns to the Free plan."""
    billing = _billing(request)
    async with org.session() as session:
        await billing.cancel(session, _ref(org))
        return await _state(session, billing, org, settings)


@router.post("/resume", operation_id="resumeSubscription")
async def resume_subscription(request: Request, org: Manager, settings: AppSettings) -> BillingOut:
    """Keep the subscription after all (undo a scheduled cancellation)."""
    billing = _billing(request)
    async with org.session() as session:
        await billing.cancel(session, _ref(org), resume=True)
        return await _state(session, billing, org, settings)
