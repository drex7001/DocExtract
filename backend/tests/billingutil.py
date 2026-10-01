"""Billing test helpers: a signed-in owner of an organization on an instance with the fake billing provider (plans,
entitlements and the credit ledger as in the cloud), buying through the fake checkout page, provider events as
Paddle's webhooks would bring them, and reading the ledger back."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import select

from docextract import clock
from docextract.auth.permissions import Role
from docextract.billing import ledger
from docextract.billing.models import CreditEntry, Subscription
from docextract.billing.provider import SubscriptionSnapshot, WebhookEvent
from docextract.billing.service import BillingService
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.ids import uuid7

from .authutil import ClientFactory
from .dashboardutil import World, make_world


async def billing_world(
    make_client: ClientFactory, admin_db: Database, *, role: str = Role.OWNER, **settings: object
) -> World:
    return await make_world(make_client, admin_db, role=role, billing_provider="fake", **settings)


async def checkout(world: World, plan: str = "starter", interval: str = "month", *, topup: bool = False) -> str:
    """Buy through the fake checkout page like a browser; returns where it sent the browser back to."""
    started = await (
        world.post("/org/billing/topup")
        if topup
        else world.post("/org/billing/checkout", json={"plan": plan, "interval": interval})
    )
    assert started.status_code == 200, started.text
    url = started.json()["url"]
    parts = urlsplit(url)
    page = await world.client.get(f"{parts.path}?{parts.query}")
    assert page.status_code == 200, page.text
    assert "Fake checkout" in page.text
    token = parse_qs(parts.query)["token"][0]
    done = await world.client.post(parts.path, data={"token": token})
    assert done.status_code == 303, done.text
    location: str = done.headers["location"]
    return location


async def state(world: World) -> dict[str, Any]:
    response = await world.get("/org/billing")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def balance(app_db: Database, org_id: uuid.UUID) -> int:
    async with tenant_session(app_db, org_id) as session:
        return await ledger.balance(session, org_id, clock.utcnow())


async def entries(admin_db: Database, org_id: uuid.UUID) -> list[CreditEntry]:
    async with admin_db.sessionmaker() as session:
        return list(
            (
                await session.execute(
                    select(CreditEntry)
                    .where(CreditEntry.organization_id == org_id)
                    .order_by(CreditEntry.created_at, CreditEntry.id)
                )
            ).scalars()
        )


async def subscription(admin_db: Database, org_id: uuid.UUID) -> Subscription:
    async with admin_db.sessionmaker() as session:
        return (
            (
                await session.execute(
                    select(Subscription)
                    .where(Subscription.organization_id == org_id)
                    .order_by(Subscription.created_at.desc())
                )
            )
            .scalars()
            .first()
        )  # type: ignore[return-value]


def snapshot_of(row: Subscription, price_id: str, **changes: object) -> SubscriptionSnapshot:
    snapshot = SubscriptionSnapshot(
        provider_subscription_id=row.provider_subscription_id,
        provider_customer_id=row.provider_customer_id,
        organization_id=row.organization_id,
        status=row.status,  # type: ignore[arg-type]
        price_id=price_id,
        current_period_start=row.current_period_start,
        current_period_end=row.current_period_end,
        cancel_at_period_end=row.cancel_at_period_end,
        canceled_at=row.canceled_at,
        updated_at=clock.utcnow(),
    )
    return replace(snapshot, **changes)  # type: ignore[arg-type]


async def deliver(world: World, app_db: Database, snapshot: SubscriptionSnapshot, event_id: str | None = None) -> str:
    """A provider webhook carrying `snapshot`, through the same path Paddle's take."""
    billing: BillingService = world.app.state.billing
    event = WebhookEvent(
        event_id or f"evt_{uuid7().hex}", "subscription.updated", clock.utcnow(), {}, subscription=snapshot
    )
    return await billing.process_event(app_db, event)


async def set_created_at(admin_db: Database, org_id: uuid.UUID, when: datetime) -> None:
    from docextract.orgs.models import Organization

    async with admin_db.sessionmaker() as session, session.begin():
        organization = await session.get(Organization, org_id)
        assert organization is not None
        organization.created_at = when
