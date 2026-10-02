"""Billing orchestration (ARCHITECTURE.md §14): what the dashboard's billing page asks for — checkout, top-ups,
plan changes, cancellation, the customer portal — through the configured provider, and the two ways the
provider's truth comes back: webhooks (`process_event`, idempotent through `billing_events`) and the daily
reconciliation (`reconcile`). Without billing (`DOCEXTRACT_BILLING_PROVIDER=none`) there is no provider and
every billing route answers 404.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.service import record
from docextract.billing import ledger
from docextract.billing.mirror import UnknownPriceError, apply_subscription, apply_topup
from docextract.billing.models import BillingEvent, Plan, Subscription
from docextract.billing.plans import ADDONS, AddonConfig, Interval, PlanCatalog, load_catalog, load_plans
from docextract.billing.provider import (
    BillingCustomer,
    BillingProvider,
    BillingProviderError,
    SubscriptionSnapshot,
    WebhookEvent,
)
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import set_tenant, tenant_session
from docextract.errors import APIError
from docextract.ids import encode_public_id
from docextract.llm.models import LlmCredential
from docextract.logs import get_logger
from docextract.observability import metrics
from docextract.orgs.models import Organization
from docextract.plugins import PluginRegistry

log = get_logger("docextract.billing")


def open_billing(settings: Settings, registry: PluginRegistry) -> BillingService:
    """The instance's billing: no provider without billing, the fake one in development, else the one a plugin
    registered under `DOCEXTRACT_BILLING_PROVIDER` (Paddle: ee/, cloud mode)."""
    if not settings.billing_enabled:
        return BillingService(None)
    addons: dict[str, AddonConfig] = {str(key): value for key, value in load_plans(settings.plans_file).addons.items()}
    if settings.billing_provider == "fake":
        from docextract.billing.fake import FakeBilling

        return BillingService(FakeBilling(settings), addons)
    factory = registry.billing_providers.get(settings.billing_provider)
    if factory is None:
        raise RuntimeError(
            f"DOCEXTRACT_BILLING_PROVIDER={settings.billing_provider} needs the plugin that provides it "
            f"(installed: {', '.join(registry.loaded) or 'none'}); Paddle billing comes with ee/ in cloud mode"
        )
    return BillingService(factory(settings), addons)


def _provider_error(exc: BillingProviderError) -> APIError:
    log.error("billing_provider_error", error=str(exc))
    return APIError(502, "billing_provider_error", f"The payment provider refused the request: {exc}")


@dataclass(frozen=True)
class OrgRef:
    org_id: uuid.UUID
    slug: str
    name: str
    email: str
    user_id: uuid.UUID | None = None


@dataclass
class ReconcileReport:
    checked: int = 0
    changed: int = 0
    unmatched: int = 0
    seen: set[str] = field(default_factory=set)


class BillingService:
    def __init__(self, provider: BillingProvider | None, addons: Mapping[str, AddonConfig] | None = None) -> None:
        self.provider = provider
        # Add-ons from the plans file (§14.2): their names and discounts; the provider sells them.
        self.addons: dict[str, AddonConfig] = dict(addons or {})

    @property
    def enabled(self) -> bool:
        return self.provider is not None

    def require(self) -> BillingProvider:
        if self.provider is None:
            raise APIError(404, "not_found", "Billing is not enabled on this instance.")
        return self.provider

    async def aclose(self) -> None:
        if self.provider is not None:
            await self.provider.aclose()

    # ---- what the dashboard asks for ----------------------------------------------------------------

    def snapshot_of(self, row: Subscription, catalog: PlanCatalog) -> SubscriptionSnapshot:
        """The mirrored subscription as the provider bills it (a scheduled downgrade is already billed)."""
        provider = self.require()
        billed = catalog.by_id[row.scheduled_plan_id or row.plan_id]
        price = provider.price_id(billed, "year" if row.billing_interval == "year" else "month")
        return SubscriptionSnapshot(
            provider_subscription_id=row.provider_subscription_id,
            provider_customer_id=row.provider_customer_id,
            organization_id=row.organization_id,
            status=row.status,  # type: ignore[arg-type]
            price_id=price or "",
            current_period_start=row.current_period_start,
            current_period_end=row.current_period_end,
            cancel_at_period_end=row.cancel_at_period_end,
            canceled_at=row.canceled_at,
            updated_at=row.provider_updated_at or row.updated_at,
            addons=frozenset(row.addons or ()),
        )

    async def _customer(self, session: AsyncSession, org: OrgRef) -> BillingCustomer:
        latest = (
            await session.execute(
                select(Subscription)
                .where(Subscription.organization_id == org.org_id, Subscription.provider == self.require().name)
                .order_by(Subscription.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return BillingCustomer(
            org_id=org.org_id,
            org_slug=org.slug,
            org_name=org.name,
            email=org.email,
            customer_id=latest.provider_customer_id if latest else None,
            subscription_id=latest.provider_subscription_id if latest and latest.status != "canceled" else None,
        )

    def _plan(self, catalog: PlanCatalog, key: str) -> Plan:
        plan = catalog.get(key)
        if plan is None or not plan.active or not plan.self_serve:
            raise APIError(404, "plan_not_found", f"No plan `{key}` can be bought here.", plan=key)
        return plan

    def _price(self, plan: Plan, interval: Interval) -> str:
        price = self.require().price_id(plan, interval)
        if price is None:
            what = "annually" if interval == "year" else "monthly"
            raise APIError(400, "invalid_request", f"The {plan.name} plan is not sold {what} here.", field="interval")
        return price

    async def checkout(self, session: AsyncSession, org: OrgRef, plan_key: str, interval: Interval) -> str:
        provider = self.require()
        catalog = await load_catalog(session)
        plan = self._plan(catalog, plan_key)
        if await ledger.current_subscription(session, org.org_id) is not None:
            raise APIError(409, "subscription_exists", "The organization has a subscription; change its plan instead.")
        try:
            url = await provider.create_checkout(await self._customer(session, org), self._price(plan, interval))
        except BillingProviderError as exc:
            raise _provider_error(exc) from None
        await record(
            session,
            "billing.checkout_started",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            meta={"plan": plan.key, "interval": interval},
        )
        return url

    async def _active(self, session: AsyncSession, org_id: uuid.UUID) -> Subscription:
        row = await ledger.current_subscription(session, org_id)
        if row is None or row.status not in ledger.GRANTING_STATUSES:
            raise APIError(409, "no_subscription", "The organization has no active subscription.")
        return row

    async def topup(self, session: AsyncSession, org: OrgRef) -> str:
        provider = self.require()
        catalog = await load_catalog(session)
        row = await self._active(session, org.org_id)
        plan = catalog.by_id[row.plan_id]
        price = provider.price_id(plan, "topup")
        if price is None:
            raise APIError(409, "invalid_request", f"The {plan.name} plan has no top-up pack.")
        try:
            url = await provider.create_topup_checkout(
                await self._customer(session, org), price, addons=frozenset(row.addons or ())
            )
        except BillingProviderError as exc:
            raise _provider_error(exc) from None
        await record(
            session,
            "billing.topup_started",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            meta={"plan": plan.key},
        )
        return url

    async def change_plan(self, session: AsyncSession, org: OrgRef, plan_key: str, interval: Interval) -> Subscription:
        """Upgrades apply at once, downgrades at the next renewal (D-037): a higher tier, or the same tier billed
        annually instead of monthly, is an upgrade."""
        provider = self.require()
        catalog = await load_catalog(session)
        plan = self._plan(catalog, plan_key)
        row = await self._active(session, org.org_id)
        current = catalog.by_id[row.plan_id]
        billed = catalog.by_id[row.scheduled_plan_id or row.plan_id]
        if billed.id == plan.id and row.billing_interval == interval:
            raise APIError(409, "invalid_request", f"The organization is already on the {plan.name} plan.")
        upgrade = plan.tier > current.tier or (
            plan.tier == current.tier and row.billing_interval == "month" and interval == "year"
        )
        try:
            snapshot = await provider.change_plan(
                self.snapshot_of(row, catalog), self._price(plan, interval), upgrade=upgrade
            )
        except BillingProviderError as exc:
            raise _provider_error(exc) from None
        result = await apply_subscription(
            session,
            org_id=org.org_id,
            snapshot=snapshot,
            provider=provider,
            catalog=catalog,
            now=clock.utcnow(),
            actor_user_id=org.user_id,
        )
        return result.subscription

    async def cancel(self, session: AsyncSession, org: OrgRef, *, resume: bool = False) -> Subscription:
        provider = self.require()
        catalog = await load_catalog(session)
        row = await self._active(session, org.org_id)
        if row.cancel_at_period_end != resume:
            return row  # already as asked
        snapshot = self.snapshot_of(row, catalog)
        try:
            changed = await (provider.resume(snapshot) if resume else provider.cancel(snapshot))
        except BillingProviderError as exc:
            raise _provider_error(exc) from None
        result = await apply_subscription(
            session,
            org_id=org.org_id,
            snapshot=changed,
            provider=provider,
            catalog=catalog,
            now=clock.utcnow(),
            actor_user_id=org.user_id,
        )
        return result.subscription

    async def set_addon(self, session: AsyncSession, org: OrgRef, addon: str, *, enabled: bool) -> Subscription:
        """Turn a subscription add-on on or off (M10). `byo_llm` needs at least one of the organization's own LLM
        keys: with it, extractions use only those keys."""
        provider = self.require()
        if addon not in ADDONS or addon not in self.addons or not provider.sells_addon(addon):
            raise APIError(404, "addon_not_found", f"The add-on `{addon}` can't be bought here.", addon=addon)
        catalog = await load_catalog(session)
        row = await self._active(session, org.org_id)
        plan = catalog.by_id[row.plan_id]
        if enabled and not plan.self_serve:
            raise APIError(409, "invalid_request", f"The {plan.name} plan's terms are set by contract.")
        if (addon in (row.addons or ())) == enabled:
            return row
        if enabled and addon == "byo_llm":
            keys = (
                await session.execute(
                    select(func.count()).select_from(LlmCredential).where(LlmCredential.organization_id == org.org_id)
                )
            ).scalar_one()
            if not keys:
                raise APIError(
                    409,
                    "llm_keys_required",
                    "Add at least one LLM key in Settings → LLM keys first: with the add-on, documents are processed "
                    "only with your own keys.",
                )
        try:
            snapshot = await provider.set_addon(self.snapshot_of(row, catalog), addon, enabled=enabled)
        except BillingProviderError as exc:
            raise _provider_error(exc) from None
        result = await apply_subscription(
            session,
            org_id=org.org_id,
            snapshot=snapshot,
            provider=provider,
            catalog=catalog,
            now=clock.utcnow(),
            actor_user_id=org.user_id,
        )
        await record(
            session,
            "billing.addon_enabled" if enabled else "billing.addon_disabled",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=addon,
        )
        return result.subscription

    async def portal(self, session: AsyncSession, org: OrgRef) -> str:
        provider = self.require()
        customer = await self._customer(session, org)
        if customer.customer_id is None:
            raise APIError(409, "no_subscription", "The organization has no billing account yet; choose a plan first.")
        try:
            return await provider.portal_url(customer)
        except BillingProviderError as exc:
            raise _provider_error(exc) from None

    # ---- what the provider says ---------------------------------------------------------------------

    async def _org_for(self, session: AsyncSession, event: WebhookEvent) -> uuid.UUID | None:
        provider = self.require()
        subscription_id = event.subscription.provider_subscription_id if event.subscription else None
        if subscription_id is not None:
            known: object = (
                await session.execute(
                    text("SELECT billing_subscription_org(:provider, :sub)"),
                    {"provider": provider.name, "sub": subscription_id},
                )
            ).scalar_one_or_none()
            if known is not None:
                return uuid.UUID(str(known))
        for candidate in (
            event.organization_id,
            event.subscription.organization_id if event.subscription else None,
            event.topup.organization_id if event.topup else None,
        ):
            if candidate is not None:
                return candidate
        customer = event.customer_id or (
            (event.subscription.provider_customer_id if event.subscription else None)
            or (event.topup.provider_customer_id if event.topup else None)
        )
        if customer is not None:
            found: object = (
                await session.execute(
                    text("SELECT billing_customer_org(:provider, :customer)"),
                    {"provider": provider.name, "customer": customer},
                )
            ).scalar_one_or_none()
            if found is not None:
                return uuid.UUID(str(found))
        return None

    async def _apply(
        self, session: AsyncSession, event: WebhookEvent, now: datetime
    ) -> tuple[str, uuid.UUID | None, str | None]:
        provider = self.require()
        if event.subscription is None and event.topup is None:
            return "ignored", None, None
        org_id = await self._org_for(session, event)
        if org_id is None:
            return "unmatched", None, "no organization is linked to this event"
        await set_tenant(session, org_id)
        if await session.get(Organization, org_id) is None:
            return "unmatched", None, f"unknown organization {org_id}"
        catalog = await load_catalog(session)
        try:
            if event.subscription is not None:
                await apply_subscription(
                    session, org_id=org_id, snapshot=event.subscription, provider=provider, catalog=catalog, now=now
                )
            if event.topup is not None:
                await apply_topup(
                    session, org_id=org_id, purchase=event.topup, provider=provider, catalog=catalog, now=now
                )
        except UnknownPriceError as exc:
            return "ignored", org_id, str(exc)
        return "processed", org_id, None

    async def process_event(self, db: Database, event: WebhookEvent) -> str:
        """Apply a provider event exactly once: the event row and its effects commit together, and a duplicate
        (a retry, or two deliveries racing) finds the row or loses on its unique key."""
        provider = self.require()
        now = clock.utcnow()
        try:
            async with db.sessionmaker() as session, session.begin():
                seen = (
                    await session.execute(
                        select(BillingEvent.id).where(
                            BillingEvent.provider == provider.name, BillingEvent.provider_event_id == event.event_id
                        )
                    )
                ).first()
                if seen is not None:
                    metrics.BILLING_EVENTS.labels("duplicate").inc()
                    return "duplicate"
                outcome, org_id, detail = await self._apply(session, event, now)
                session.add(
                    BillingEvent(
                        provider=provider.name,
                        provider_event_id=event.event_id,
                        type=event.type,
                        occurred_at=event.occurred_at,
                        payload=event.payload,
                        outcome=outcome,
                        org_ref=encode_public_id("org", org_id) if org_id else None,
                        detail=detail,
                        processed_at=now,
                    )
                )
                await session.flush()
        except IntegrityError:
            outcome = "duplicate"
        metrics.BILLING_EVENTS.labels(outcome).inc()
        if outcome != "duplicate":
            log.info("billing_event", event_id=event.event_id, type=event.type, outcome=outcome, detail=detail)
        return outcome

    async def _mirror_one(self, db: Database, snapshot: SubscriptionSnapshot, now: datetime) -> bool | None:
        """Reconcile one subscription; None when no organization is linked to it."""
        provider = self.require()
        async with db.sessionmaker() as session:
            org_id = await self._org_for(session, WebhookEvent("", "reconcile", None, {}, subscription=snapshot))
        if org_id is None:
            return None
        async with tenant_session(db, org_id) as session:
            if await session.get(Organization, org_id) is None:
                return None
            try:
                result = await apply_subscription(
                    session,
                    org_id=org_id,
                    snapshot=snapshot,
                    provider=provider,
                    catalog=await load_catalog(session),
                    now=now,
                )
            except UnknownPriceError as exc:
                log.warning(
                    "billing_reconcile_unknown_price", subscription=snapshot.provider_subscription_id, error=str(exc)
                )
                return False
        if result.changed:
            log.warning("billing_reconcile_drift", subscription=snapshot.provider_subscription_id, org_id=str(org_id))
        return result.changed

    async def reconcile(self, db: Database, now: datetime) -> ReconcileReport:
        """Re-read the provider's subscriptions and fix drift (§14.1): every open one it lists, then every one the
        mirror still thinks is open."""
        provider = self.require()
        report = ReconcileReport()
        async for snapshot in provider.list_subscriptions():
            report.seen.add(snapshot.provider_subscription_id)
            outcome = await self._mirror_one(db, snapshot, now)
            report.checked += 1
            report.changed += bool(outcome)
            report.unmatched += outcome is None
        async with db.sessionmaker() as session:
            rows = (
                await session.execute(
                    text("SELECT organization_id, provider_subscription_id FROM billing_open_subscriptions(:p)"),
                    {"p": provider.name},
                )
            ).all()
        for _org_id, subscription_id in rows:
            if subscription_id in report.seen:
                continue
            found = await provider.get_subscription(subscription_id)
            if found is None:
                continue
            outcome = await self._mirror_one(db, found, now)
            report.checked += 1
            report.changed += bool(outcome)
        log.info("billing_reconciled", checked=report.checked, changed=report.changed, unmatched=report.unmatched)
        return report
