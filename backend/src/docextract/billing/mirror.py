"""Mirroring the provider into the database (ARCHITECTURE.md §14.1, D-037): subscription snapshots become
`subscriptions` rows and the organization's plan; top-up purchases become ledger lots. Runs inside the
organization's tenant transaction, from webhooks, from the daily reconciliation and right after a plan change
made in the dashboard. Applying the same snapshot twice changes nothing; older snapshots are ignored.

Plan changes (D-037): a higher tier applies at once and grants the extra included pages for the rest of the
current period, prorated; a lower tier is what the provider bills from the next renewal, so the current plan
stays (`scheduled_plan_id`) until a new period starts. A canceled or paused subscription puts the organization
back on Free and expires what is left of the plan's credits.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.audit.service import record
from docextract.billing import ledger
from docextract.billing.entitlements import resolve
from docextract.billing.models import Plan, Subscription
from docextract.billing.plans import PlanCatalog, PriceKind
from docextract.billing.provider import BillingProvider, SubscriptionSnapshot, TopupPurchase, interval_of
from docextract.orgs.models import Organization


class UnknownPriceError(Exception):
    """The provider names a price no plan sells."""


@dataclass(frozen=True)
class PriceMatch:
    plan: Plan
    kind: PriceKind


PRICE_KINDS: tuple[PriceKind, ...] = ("month", "year", "topup")


def match_price(provider: BillingProvider, catalog: PlanCatalog, price_id: str) -> PriceMatch:
    for plan in catalog.plans:
        for kind in PRICE_KINDS:
            if provider.price_id(plan, kind) == price_id:
                return PriceMatch(plan, kind)
    raise UnknownPriceError(f"no plan sells the price {price_id!r}")


@dataclass(frozen=True)
class MirrorResult:
    subscription: Subscription
    changed: bool
    stale: bool = False


def _fields(row: Subscription) -> tuple[object, ...]:
    return (
        row.plan_id,
        row.scheduled_plan_id,
        row.status,
        row.billing_interval,
        row.current_period_start,
        row.current_period_end,
        row.cancel_at_period_end,
        row.canceled_at,
        row.provider_customer_id,
        tuple(sorted(row.addons or ())),
    )


async def apply_subscription(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    snapshot: SubscriptionSnapshot,
    provider: BillingProvider,
    catalog: PlanCatalog,
    now: datetime,
    actor_user_id: uuid.UUID | None = None,
) -> MirrorResult:
    match = match_price(provider, catalog, snapshot.price_id)
    if match.kind == "topup":
        raise UnknownPriceError(f"the price {snapshot.price_id!r} is a top-up, not a subscription")
    row = (
        await session.execute(
            select(Subscription)
            .where(
                Subscription.provider == provider.name,
                Subscription.provider_subscription_id == snapshot.provider_subscription_id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is not None and row.provider_updated_at is not None and snapshot.updated_at < row.provider_updated_at:
        return MirrorResult(row, changed=False, stale=True)

    billed = match.plan
    upgraded_from: Plan | None = None
    if row is None:
        row = Subscription(
            organization_id=org_id,
            plan_id=billed.id,
            provider=provider.name,
            provider_subscription_id=snapshot.provider_subscription_id,
            status=snapshot.status,
            billing_interval=interval_of(match.kind),
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        before: tuple[object, ...] = ()
        effective = billed
    else:
        before = _fields(row)
        current = catalog.by_id[row.plan_id]
        new_period = snapshot.current_period_start != row.current_period_start
        if new_period or billed.tier >= current.tier:
            effective = billed  # a renewal (a scheduled downgrade lands), an upgrade, or the same plan
            if billed.tier > current.tier and not new_period:
                upgraded_from = current
        else:
            effective = current  # a downgrade: billed from the next renewal, the current plan stays until then
    was_current = row.status in ledger.CURRENT_STATUSES
    row.plan_id = effective.id
    row.scheduled_plan_id = billed.id if billed.id != effective.id else None
    row.status = snapshot.status
    row.billing_interval = interval_of(match.kind)
    row.current_period_start = snapshot.current_period_start
    row.current_period_end = snapshot.current_period_end
    row.cancel_at_period_end = snapshot.cancel_at_period_end
    row.canceled_at = snapshot.canceled_at
    row.provider_customer_id = snapshot.provider_customer_id or row.provider_customer_id
    row.addons = sorted(snapshot.addons)
    row.provider_updated_at = snapshot.updated_at
    row.updated_at = now
    changed = _fields(row) != before

    organization = await session.get(Organization, org_id, with_for_update=True)
    assert organization is not None
    is_current = row.status in ledger.CURRENT_STATUSES
    if is_current:
        organization.plan_id = effective.id
    elif organization.plan_id == effective.id or was_current:
        organization.plan_id = None  # back to Free
    await session.flush()

    if was_current and not is_current:
        await ledger.lock_org(session, org_id)
        await ledger.expire_lots(session, org_id, now, plan_grants=True)
    await ledger.ensure_period_grant(session, org_id, now)
    if upgraded_from is not None and row.status in ledger.GRANTING_STATUSES:
        await _prorated_upgrade_grant(session, org_id, row, upgraded_from, effective, organization, now)
    if changed:
        await record(
            session,
            "billing.subscription_updated",
            organization_id=org_id,
            actor_user_id=actor_user_id,
            subject=row.provider_subscription_id,
            meta={
                "plan": effective.key,
                "scheduled_plan": billed.key if billed.id != effective.id else None,
                "status": row.status,
                "interval": row.billing_interval,
                "cancel_at_period_end": row.cancel_at_period_end,
                "addons": list(row.addons or ()),
            },
        )
    return MirrorResult(row, changed=changed)


async def _prorated_upgrade_grant(
    session: AsyncSession,
    org_id: uuid.UUID,
    row: Subscription,
    old: Plan,
    new: Plan,
    organization: Organization,
    now: datetime,
) -> None:
    period = await ledger.current_period(session, org_id, now)
    extra = (resolve(new, organization.plan_overrides).included_pages or 0) - (
        resolve(old, organization.plan_overrides).included_pages or 0
    )
    span = (period.end - period.start).total_seconds()
    if extra <= 0 or span <= 0:
        return
    left = max(0.0, (period.end - now).total_seconds()) / span
    pages = math.floor(extra * left)
    await ledger.lock_org(session, org_id)
    await ledger.add_lot(
        session,
        org_id,
        entry_type="grant",
        pages=pages,
        # one per period and plan: upgrading, downgrading and upgrading again doesn't grant twice
        reference=f"upgrade:{row.provider_subscription_id}:{period.start.isoformat()}:{new.key}",
        expires_at=period.end + ledger.GRACE,
        now=now,
        note=f"Upgrade to {new.name} (prorated)",
    )


async def apply_topup(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    purchase: TopupPurchase,
    provider: BillingProvider,
    catalog: PlanCatalog,
    now: datetime,
) -> bool:
    match = match_price(provider, catalog, purchase.price_id)
    if match.kind != "topup" or not match.plan.topup_pages:
        raise UnknownPriceError(f"the price {purchase.price_id!r} is not a top-up pack")
    pages = match.plan.topup_pages * max(purchase.quantity, 1)
    added = await ledger.topup(
        session, org_id, pages=pages, reference=purchase.reference, purchased_at=purchase.purchased_at, now=now
    )
    if added:
        await record(
            session,
            "billing.topup_purchased",
            organization_id=org_id,
            subject=purchase.reference,
            meta={"pages": pages, "plan": match.plan.key},
        )
    return added
