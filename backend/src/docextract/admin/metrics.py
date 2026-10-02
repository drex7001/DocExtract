"""Operator console metrics (§15.2), read across organizations through the admin role.

**Business**: organizations by plan, MRR (monthly subscriptions at their price, annual ones ÷ 12, operator-set plans
at their override or list price), churn (subscriptions canceled in the last 30 days against those active), Free →
paid conversion of the organizations created in the last 30 days (there are no trials), the busiest organizations,
and revenue against LLM cost per organization over 30 days — flagged when the cost passes half the revenue.

**Operations**: the job queue (ready, scheduled, running, oldest waiting job), jobs finished per minute, failure
codes of the last 24 h, breaker states (and the kill-switch), LLM calls of the last hour per model (error rate,
latency percentiles, fallbacks), LLM spend today against the previous 7 days' average (a spike above twice it), and
webhook deliveries of the last 24 h.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.analytics.models import UsageDaily
from docextract.billing.ledger import CURRENT_STATUSES
from docextract.billing.models import CreditEntry, Plan, Subscription
from docextract.extractions.models import Extraction
from docextract.ids import encode_public_id
from docextract.llm.models import LlmCall, ProviderHealth
from docextract.orgs.models import Organization
from docextract.webhooks.models import WebhookDelivery

CENT = Decimal("0.01")
WINDOW = dt.timedelta(days=30)
COST_SHARE_FLAG = Decimal("0.5")
SPIKE_FACTOR = Decimal(2)

# What the platform pays its providers: calls on organizations' own keys (M10) are theirs, not a cost of ours.
PLATFORM_LLM_COST = UsageDaily.llm_cost_usd - UsageDaily.byo_llm_cost_usd


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value)) if value is not None and not isinstance(value, bool) else None
    except ArithmeticError:
        return None


def monthly_value(
    plan: Plan, interval: str | None, overrides: dict[str, Any] | None, discount_percent: Decimal = Decimal(0)
) -> Decimal:
    """What a plan brings in per month: an operator's `monthly_price_usd`, else the annual price ÷ 12 or the
    monthly price, less a subscription add-on's discount (the BYO-LLM add-on, M10)."""
    override = _decimal((overrides or {}).get("monthly_price_usd"))
    if override is not None:
        return override
    if interval == "year" and plan.annual_price_usd is not None:
        price = plan.annual_price_usd / 12
    else:
        price = plan.monthly_price_usd
    return price * (100 - discount_percent) / 100


# ---- business ---------------------------------------------------------------------------------------


class PlanCount(BaseModel):
    plan: str
    organizations: int
    mrr_usd: Decimal


class OrgRef(BaseModel):
    id: str
    name: str
    slug: str
    plan: str


class TopOrg(OrgRef):
    documents: int
    pages: int


class Margin(OrgRef):
    revenue_usd: Decimal = Field(description="30 days: the plan's monthly value plus top-ups bought.")
    llm_cost_usd: Decimal
    cost_share: Decimal | None = Field(description="LLM cost ÷ revenue; null without revenue.")
    flagged: bool = Field(description="LLM cost above half the revenue, or any cost without revenue.")


class Business(BaseModel):
    organizations: int
    by_plan: list[PlanCount]
    mrr_usd: Decimal
    active_subscriptions: int
    canceled_30d: int
    churn_30d: Decimal | None = Field(description="Canceled ÷ (active + canceled), last 30 days.")
    created_30d: int
    converted_30d: int = Field(description="Of the organizations created in the last 30 days, those that subscribed.")
    top_by_pages: list[TopOrg]
    margins: list[Margin] = Field(description="Highest cost share first.")


async def business(
    session: AsyncSession, now: dt.datetime, addon_discounts: Mapping[str, Decimal] | None = None
) -> Business:
    """`addon_discounts`: add-on → its discount in percent (plans.yaml `addons`)."""
    since = now - WINDOW
    plans = {plan.id: plan for plan in (await session.execute(select(Plan))).scalars()}
    free = next(plan for plan in plans.values() if plan.key == "free")
    orgs = {org.id: org for org in (await session.execute(select(Organization))).scalars()}
    current = {
        row.organization_id: row
        for row in (
            await session.execute(
                select(Subscription).where(Subscription.status.in_(CURRENT_STATUSES)).order_by(Subscription.created_at)
            )
        ).scalars()
    }

    def plan_of(org: Organization) -> Plan:
        return plans.get(org.plan_id, free) if org.plan_id else free

    value: dict[Any, Decimal] = {}
    for org in orgs.values():
        plan = plan_of(org)
        sub = current.get(org.id)
        addons = (sub.addons or ()) if sub is not None else ()
        discount = sum(((addon_discounts or {}).get(addon, Decimal(0)) for addon in addons), Decimal(0))
        value[org.id] = monthly_value(plan, sub.billing_interval if sub else None, org.plan_overrides, discount)
    by_plan: dict[str, PlanCount] = {}
    for org in orgs.values():
        plan = plan_of(org)
        entry = by_plan.setdefault(plan.key, PlanCount(plan=plan.key, organizations=0, mrr_usd=Decimal(0)))
        entry.organizations += 1
        entry.mrr_usd += value[org.id]
    for entry in by_plan.values():
        entry.mrr_usd = entry.mrr_usd.quantize(CENT)

    canceled = (
        await session.execute(
            select(func.count()).where(
                Subscription.status == "canceled",
                func.coalesce(Subscription.canceled_at, Subscription.updated_at) >= since,
            )
        )
    ).scalar_one()
    created = [org for org in orgs.values() if org.created_at >= since]
    subscribed = set(
        (
            await session.execute(
                select(Subscription.organization_id).where(
                    Subscription.organization_id.in_([org.id for org in created] or [None])
                )
            )
        ).scalars()
    )
    usage = (
        await session.execute(
            select(
                UsageDaily.organization_id,
                func.sum(UsageDaily.documents),
                func.sum(UsageDaily.pages),
                func.sum(PLATFORM_LLM_COST),
            )
            .where(UsageDaily.date >= since.date())
            .group_by(UsageDaily.organization_id)
        )
    ).all()
    topups: dict[Any, int] = dict(
        (
            await session.execute(
                select(CreditEntry.organization_id, func.sum(CreditEntry.pages))
                .where(CreditEntry.entry_type == "topup", CreditEntry.created_at >= since)
                .group_by(CreditEntry.organization_id)
            )
        ).all()
    )

    def ref(org: Organization) -> dict[str, str]:
        return {"id": encode_public_id("org", org.id), "name": org.name, "slug": org.slug, "plan": plan_of(org).key}

    top = sorted(
        (
            TopOrg(**ref(orgs[org_id]), documents=int(documents), pages=int(pages))
            for org_id, documents, pages, _ in usage
            if org_id in orgs
        ),
        key=lambda item: (-item.pages, item.slug),
    )[:10]
    margins = []
    costs = {org_id: cost for org_id, _, _, cost in usage if cost}
    for org_id in set(costs) | {org_id for org_id, amount in value.items() if amount > 0}:
        found = orgs.get(org_id)
        if found is None:
            continue
        org = found
        plan = plan_of(org)
        revenue = value[org_id]
        if topups.get(org_id) and plan.topup_pages and plan.topup_price_usd is not None:
            revenue += plan.topup_price_usd * Decimal(int(topups[org_id])) / plan.topup_pages
        cost = Decimal(costs.get(org_id) or 0)
        share = (cost / revenue).quantize(Decimal("0.0001")) if revenue > 0 else None
        margins.append(
            Margin(
                **ref(org),
                revenue_usd=revenue.quantize(CENT),
                llm_cost_usd=cost.quantize(Decimal("0.000001")),
                cost_share=share,
                flagged=(share is not None and share > COST_SHARE_FLAG) or (revenue == 0 and cost > 0),
            )
        )
    margins.sort(key=lambda item: (not item.flagged, -(item.cost_share or Decimal(0)), -item.llm_cost_usd))
    active = len(current)
    return Business(
        organizations=len(orgs),
        by_plan=sorted(by_plan.values(), key=lambda item: item.plan),
        mrr_usd=sum(value.values(), Decimal(0)).quantize(CENT),
        active_subscriptions=active,
        canceled_30d=int(canceled),
        churn_30d=(Decimal(canceled) / (active + canceled)).quantize(Decimal("0.0001")) if active + canceled else None,
        created_30d=len(created),
        converted_30d=len(subscribed),
        top_by_pages=top,
        margins=margins[:50],
    )


# ---- operations -------------------------------------------------------------------------------------


class QueueStats(BaseModel):
    queue: str
    ready: int = Field(description="Jobs waiting to run now.")
    scheduled: int = Field(description="Jobs scheduled for later (retries, waits).")
    running: int
    oldest_ready_s: int | None = Field(description="How long the oldest ready job has waited.")


class FailureCount(BaseModel):
    code: str
    count: int


class Breaker(BaseModel):
    provider: str
    model: str
    state: str
    forced_open: bool
    forced_reason: str | None
    open_until: dt.datetime | None
    last_error_class: str | None
    updated_at: dt.datetime


class ModelCalls(BaseModel):
    provider: str
    model: str
    calls: int
    errors: int
    fallbacks: int = Field(description="Calls made as a fallback (not the route's first choice).")
    p50_ms: int | None
    p95_ms: int | None


class Spend(BaseModel):
    today_usd: Decimal
    average_7d_usd: Decimal = Field(description="Average of the 7 days before today.")
    spike: bool = Field(description="Today above twice the average.")


class WebhookStats(BaseModel):
    succeeded: int
    failed: int
    pending: int


class Operations(BaseModel):
    queues: list[QueueStats]
    jobs_per_min: Decimal = Field(description="Jobs finished per minute over the last 10 minutes.")
    failures_24h: list[FailureCount]
    breakers: list[Breaker]
    llm_last_hour: list[ModelCalls]
    fallback_rate_24h: Decimal | None = Field(description="Share of successful LLM calls that were fallbacks.")
    spend: Spend
    webhooks_24h: WebhookStats


async def operations(session: AsyncSession, now: dt.datetime) -> Operations:
    day_ago = now - dt.timedelta(hours=24)
    queues = [
        QueueStats(
            queue=row.queue_name,
            ready=int(row.ready),
            scheduled=int(row.scheduled),
            running=int(row.running),
            oldest_ready_s=int(row.oldest) if row.oldest is not None else None,
        )
        for row in (
            await session.execute(
                text(
                    "SELECT j.queue_name, "
                    "count(*) FILTER (WHERE j.status = 'todo' AND (j.scheduled_at IS NULL OR j.scheduled_at <= :now)) "
                    "  AS ready, "
                    "count(*) FILTER (WHERE j.status = 'todo' AND j.scheduled_at > :now) AS scheduled, "
                    "count(*) FILTER (WHERE j.status = 'doing') AS running, "
                    "EXTRACT(EPOCH FROM :now - min(GREATEST(e.at, COALESCE(j.scheduled_at, e.at))) "
                    "  FILTER (WHERE j.status = 'todo' AND (j.scheduled_at IS NULL OR j.scheduled_at <= :now))) "
                    "  AS oldest "
                    "FROM procrastinate_jobs j LEFT JOIN procrastinate_events e "
                    "  ON e.job_id = j.id AND e.type = 'deferred' "
                    "WHERE j.status IN ('todo', 'doing') GROUP BY j.queue_name ORDER BY j.queue_name"
                ),
                {"now": now},
            )
        ).all()
    ]
    finished: int = (
        await session.execute(
            text("SELECT count(*) FROM procrastinate_events WHERE type IN ('succeeded', 'failed') AND at >= :since"),
            {"since": now - dt.timedelta(minutes=10)},
        )
    ).scalar_one()
    failures = [
        FailureCount(code=code or "unknown", count=int(count))
        for code, count in (
            await session.execute(
                select(Extraction.failure_code, func.count())
                .where(Extraction.status == "failed", Extraction.completed_at >= day_ago)
                .group_by(Extraction.failure_code)
                .order_by(func.count().desc())
            )
        ).all()
    ]
    breakers = [
        Breaker(
            provider=row.provider,
            model=row.model,
            state=row.state,
            forced_open=row.forced_open,
            forced_reason=row.forced_reason,
            open_until=row.open_until,
            last_error_class=row.last_error_class,
            updated_at=row.updated_at,
        )
        for row in (
            await session.execute(select(ProviderHealth).order_by(ProviderHealth.provider, ProviderHealth.model))
        ).scalars()
    ]
    calls = (
        await session.execute(
            select(
                LlmCall.provider,
                LlmCall.model,
                func.count(),
                func.count().filter(LlmCall.status == "error"),
                func.count().filter(LlmCall.fallback_depth > 0),
                func.percentile_cont(0.5).within_group(LlmCall.latency_ms).filter(LlmCall.status != "skipped"),
                func.percentile_cont(0.95).within_group(LlmCall.latency_ms).filter(LlmCall.status != "skipped"),
            )
            .where(LlmCall.created_at >= now - dt.timedelta(hours=1))
            .group_by(LlmCall.provider, LlmCall.model)
            .order_by(LlmCall.provider, LlmCall.model)
        )
    ).all()
    ok_calls, fallback_calls = (
        await session.execute(
            select(func.count(), func.count().filter(LlmCall.fallback_depth > 0)).where(
                LlmCall.created_at >= day_ago, LlmCall.status == "ok"
            )
        )
    ).one()
    today = now.astimezone(dt.UTC).date()
    spend_rows: dict[dt.date, Decimal] = defaultdict(Decimal)
    for day, cost in (
        await session.execute(
            select(UsageDaily.date, func.sum(PLATFORM_LLM_COST))
            .where(UsageDaily.date >= today - dt.timedelta(days=7))
            .group_by(UsageDaily.date)
        )
    ).all():
        spend_rows[day] = Decimal(cost)
    today_cost = spend_rows.get(today, Decimal(0))
    average = sum((spend_rows.get(today - dt.timedelta(days=n), Decimal(0)) for n in range(1, 8)), Decimal(0)) / 7
    deliveries: dict[str, int] = dict(
        (
            await session.execute(
                select(WebhookDelivery.status, func.count())
                .where(WebhookDelivery.created_at >= day_ago, WebhookDelivery.kind != "test")
                .group_by(WebhookDelivery.status)
            )
        ).all()
    )
    return Operations(
        queues=queues,
        jobs_per_min=(Decimal(finished) / 10).quantize(Decimal("0.1")),
        failures_24h=failures,
        breakers=breakers,
        llm_last_hour=[
            ModelCalls(
                provider=provider,
                model=model,
                calls=int(count),
                errors=int(errors),
                fallbacks=int(fallbacks),
                p50_ms=round(p50) if p50 is not None else None,
                p95_ms=round(p95) if p95 is not None else None,
            )
            for provider, model, count, errors, fallbacks, p50, p95 in calls
        ],
        fallback_rate_24h=(Decimal(fallback_calls) / ok_calls).quantize(Decimal("0.0001")) if ok_calls else None,
        spend=Spend(
            today_usd=today_cost.quantize(Decimal("0.000001")),
            average_7d_usd=average.quantize(Decimal("0.000001")),
            spike=average > 0 and today_cost > SPIKE_FACTOR * average,
        ),
        webhooks_24h=WebhookStats(
            succeeded=deliveries.get("succeeded", 0),
            failed=deliveries.get("failed", 0),
            pending=deliveries.get("pending", 0),
        ),
    )
