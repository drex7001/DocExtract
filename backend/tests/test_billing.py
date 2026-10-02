"""Billing (M8, ARCHITECTURE.md §14, D-037) on the fake provider: plans and entitlements, the credit ledger (reserve /
commit / release per run, grants, top-ups, expiry), the subscription mirror (checkout, upgrades now, downgrades
at renewal, cancellation), idempotent provider events, plan limits on the API, and the scheduled billing work."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text

from docextract import clock
from docextract.auth.permissions import Role
from docextract.billing import ledger, maintenance
from docextract.billing.credits import Charge, InsufficientCreditsError
from docextract.billing.entitlements import UNLIMITED, entitlements, resolve
from docextract.billing.models import BillingEvent, CreditEntry, Plan
from docextract.billing.plans import PlanConfigError, load_plans, sync_plans
from docextract.billing.provider import TopupPurchase, WebhookEvent
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.extractions.models import Extraction
from docextract.ids import decode_public_id, uuid7
from docextract.orgs.models import Organization
from docextract.pipeline import worker

from . import apiutil, billingutil, pipelineutil
from .authutil import API, ClientFactory, freeze_clock, login
from .conftest import make_settings
from .dashboardutil import join, process

# ---- plans and entitlements -------------------------------------------------------------------------


def test_shipped_plans_load() -> None:
    plans = load_plans(environ={})
    assert list(plans.plans) == ["free", "starter", "growth", "scale", "enterprise"]
    free, starter, scale = plans.plans["free"], plans.plans["starter"], plans.plans["scale"]
    assert (free.included_pages, free.limits.members, free.limits.retention_days, free.limits.concurrency) == (
        50,
        1,
        7,
        2,
    )
    assert starter.monthly_price_usd == Decimal("19")
    assert starter.annual_price_usd == Decimal("190")
    assert starter.topup is not None
    assert (starter.topup.pages, starter.topup.price_usd) == (1000, Decimal("20"))
    assert starter.paddle.monthly is None  # no DOCEXTRACT_PADDLE_PRICE_* set
    assert "byo_storage" in scale.features  # D-037: Scale and Enterprise
    assert "byo_storage" in plans.plans["enterprise"].features


def test_plan_prices_come_from_the_environment() -> None:
    plans = load_plans(environ={"DOCEXTRACT_PADDLE_PRICE_STARTER_MONTHLY": "pri_01starter"})
    assert plans.plans["starter"].paddle.monthly == "pri_01starter"
    with pytest.raises(PlanConfigError, match="Paddle price id"):
        load_plans(environ={"DOCEXTRACT_PADDLE_PRICE_STARTER_MONTHLY": "price_123"})


def test_invalid_plan_files_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "plans.yaml"
    path.write_text("plans:\n  starter: {name: Starter, tier: 1, monthly_price_usd: '19', included_pages: 10}\n")
    with pytest.raises(PlanConfigError, match="`free` plan is required"):
        load_plans(path)
    path.write_text(
        "plans:\n  free: {name: Free, tier: 0, monthly_price_usd: '0', included_pages: 1, features: [teleport]}\n"
    )
    with pytest.raises(PlanConfigError, match="features"):
        load_plans(path)


async def test_plan_sync_is_idempotent_and_deactivates(admin_db: Database, tmp_path: Path) -> None:
    assert (await sync_plans(admin_db, load_plans(environ={}))).created == []  # migrate synced them
    report = await sync_plans(admin_db, load_plans(environ={}))
    assert report.updated == []
    assert len(report.unchanged) == 5
    path = tmp_path / "plans.yaml"
    path.write_text(
        "plans:\n  free: {name: Free, tier: 0, monthly_price_usd: '0', included_pages: 50,"
        " self_serve: false, limits: {members: 1, custom_templates: 0, retention_days: 7, concurrency: 2}}\n"
    )
    try:
        assert sorted((await sync_plans(admin_db, load_plans(path))).deactivated) == [
            "enterprise",
            "growth",
            "scale",
            "starter",
        ]
    finally:
        assert sorted((await sync_plans(admin_db, load_plans(environ={}))).updated) == [
            "enterprise",
            "growth",
            "scale",
            "starter",
        ]


async def test_the_app_role_cannot_change_plans(app_db: Database) -> None:
    with pytest.raises(Exception, match="permission denied"):
        async with app_db.sessionmaker() as session, session.begin():
            await session.execute(text("UPDATE plans SET included_pages = 1000000"))


async def test_entitlements_resolve_overrides(admin_db: Database) -> None:
    async with admin_db.sessionmaker() as session:
        growth = (await session.execute(select(Plan).where(Plan.key == "growth"))).scalar_one()
    plain = resolve(growth, {})
    assert (plain.limit("members"), plain.limit("custom_templates"), plain.has("auto_classify")) == (10, None, True)
    custom = resolve(
        growth, {"limits": {"members": None, "concurrency": 40}, "features": ["webhooks"], "included_pages": 9000}
    )
    assert (custom.limit("members"), custom.limit("concurrency"), custom.included_pages) == (None, 40, 9000)
    assert custom.has("webhooks")
    assert not custom.has("auto_classify")
    assert UNLIMITED.has("byo_storage")
    assert not UNLIMITED.has("sso")  # community edition: ee/ features need a licence (or cloud mode)
    assert UNLIMITED.limit("members") is None
    with_addon = resolve(growth, {}, frozenset({"byo_llm"}))
    assert with_addon.has("byo_llm")
    assert not plain.has("byo_llm")


def test_ee_features_need_the_edition(enterprise: object) -> None:
    assert UNLIMITED.has("sso")
    assert UNLIMITED.has("custom_roles")


# ---- months -----------------------------------------------------------------------------------------


def test_months_keep_their_day() -> None:
    jan31 = datetime(2026, 1, 31, 10, tzinfo=UTC)
    assert ledger.add_months(jan31, 1) == datetime(2026, 2, 28, 10, tzinfo=UTC)
    assert ledger.add_months(jan31, 2) == datetime(2026, 3, 31, 10, tzinfo=UTC)
    assert ledger.add_months(datetime(2027, 12, 31, tzinfo=UTC), 2) == datetime(2028, 2, 29, tzinfo=UTC)
    start, end = ledger.month_slice(jan31, datetime(2026, 3, 30, tzinfo=UTC))
    assert (start, end) == (datetime(2026, 2, 28, 10, tzinfo=UTC), datetime(2026, 3, 31, 10, tzinfo=UTC))
    assert ledger.month_slice(jan31, jan31) == (jan31, datetime(2026, 2, 28, 10, tzinfo=UTC))


# ---- the Free plan and the ledger -------------------------------------------------------------------


async def test_free_plan_grant_reserve_commit_and_release(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    billing = await billingutil.state(world)
    assert billing["plan"]["plan"] == "free"
    assert billing["subscription"] is None
    assert (billing["credits"]["balance"], billing["credits"]["included_pages"]) == (50, 50)
    assert billing["plans"][0]["key"] == "starter"  # Free and Enterprise aren't sold here
    assert billing["plans"][0]["monthly_price_usd"] == "19.00"  # decimal strings (D-017)

    done = await world.upload("born-digital")
    assert await billingutil.balance(app_db, world.org.id) == 49
    await process(world, app_db, done, pipelineutil.fake_llm({"extract": ["a"]}))
    failed = await world.upload("encrypted-pdf")
    assert await billingutil.balance(app_db, world.org.id) == 48
    await process(world, app_db, failed)
    assert await billingutil.balance(app_db, world.org.id) == 49  # failures are never charged (§14.4)

    rows = await billingutil.entries(admin_db, world.org.id)
    assert [(row.entry_type, row.pages) for row in rows] == [
        ("grant", 50),
        ("reserve", -1),
        ("commit", 0),
        ("reserve", -1),
        ("release", 1),
    ]
    done_id, failed_id = decode_public_id("ext", done), decode_public_id("ext", failed)
    assert {(row.extraction_id, row.run) for row in rows[1:]} == {(done_id, 1), (failed_id, 1)}

    usage = (
        await (await make_client(app=world.app)).get("/v1/usage", headers=(await _api_key(admin_db, world)))
    ).json()
    assert (usage["unlimited"], usage["pages_included"], usage["credits_remaining"], usage["pages_used"]) == (
        False,
        50,
        49,
        1,
    )
    ledger_page = (await world.get("/org/billing/ledger", params={"limit": 2})).json()
    assert [item["type"] for item in ledger_page["items"]] == ["release", "reserve"]
    assert ledger_page["items"][0]["document_id"] == failed
    assert ledger_page["next_cursor"]
    rest = (await world.get("/org/billing/ledger", params={"cursor": ledger_page["next_cursor"]})).json()
    assert [item["type"] for item in rest["items"]] == ["commit", "reserve", "grant"]


async def _api_key(admin_db: Database, world: Any) -> dict[str, str]:
    key, _ = await apiutil.create_api_key(admin_db, world.org.id)
    return apiutil.bearer(key)


async def test_uploads_beyond_the_balance_get_402(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    async with tenant_session(app_db, world.org.id) as session:
        await ledger.ensure_period_grant(session, world.org.id, clock.utcnow())
        await ledger.adjust(session, world.org.id, pages=-50, note="test", actor_user_id=None, now=clock.utcnow())
    client = await make_client(app=world.app)
    body, content_type = apiutil.multipart(
        [("file", "doc.pdf", "application/pdf", pipelineutil.seed_document("born-digital"))]
    )
    refused = await client.post(
        "/v1/extractions", content=body, headers={**await _api_key(admin_db, world), "Content-Type": content_type}
    )
    assert refused.status_code == 402, refused.text
    assert refused.json()["error"] | {"request_id": None} == {
        "code": "insufficient_credits",
        "message": "Not enough page credits for this document.",
        "pages_required": 1,
        "pages_remaining": 0,
        "request_id": None,
    }
    async with admin_db.sessionmaker() as session:
        count = (await session.execute(select(Extraction).where(Extraction.organization_id == world.org.id))).all()
    assert count == []  # nothing stored


async def test_concurrent_reservations_cannot_overdraw(admin_db: Database, app_db: Database) -> None:
    org = await apiutil.create_api_org(admin_db)
    async with tenant_session(app_db, org.id) as session:
        await ledger.ensure_period_grant(session, org.id, clock.utcnow())  # 50 Free pages
        await ledger.adjust(session, org.id, pages=-45, note="leave 5", actor_user_id=None, now=clock.utcnow())
    credits = ledger.LedgerCredits()

    async def reserve() -> bool:
        try:
            async with tenant_session(app_db, org.id) as session:
                await credits.reserve(session, org_id=org.id, charge=Charge(extraction_id=uuid.uuid4(), run=1), pages=1)
                await asyncio.sleep(0.01)  # hold the lock a moment
            return True
        except InsufficientCreditsError:
            return False

    with pytest.raises(Exception, match="foreign key"):  # reservations point at real extractions
        await reserve()
    # Real extractions to reserve for:
    ids = []
    async with admin_db.sessionmaker() as session, session.begin():
        for _ in range(12):
            extraction = _extraction_row(org.id)
            session.add(extraction)
            ids.append(extraction.id)

    async def reserve_for(extraction_id: uuid.UUID) -> bool:
        try:
            async with tenant_session(app_db, org.id) as session:
                await credits.reserve(session, org_id=org.id, charge=Charge.extraction(extraction_id, 1), pages=1)
                await asyncio.sleep(0.01)
            return True
        except InsufficientCreditsError:
            return False

    results = await asyncio.gather(*(reserve_for(extraction_id) for extraction_id in ids))
    assert sum(results) == 5
    assert await billingutil.balance(app_db, org.id) == 0


def _extraction_row(org_id: uuid.UUID) -> Extraction:
    now = clock.utcnow()
    return Extraction(
        id=uuid7(),
        organization_id=org_id,
        source="api",
        mode="live",
        template_key="invoice",
        status="queued",
        file_mime="application/pdf",
        file_size=1,
        file_sha256="0" * 64,
        storage_key="x",
        page_count=1,
        queued_at=now,
        created_at=now,
    )


async def test_reruns_test_runs_and_deletes_are_charged_per_run(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    await billingutil.checkout(world, "growth")  # custom templates for the test run
    first = await world.upload("born-digital")
    await process(world, app_db, first, pipelineutil.fake_llm({"extract": ["a"]}))
    before = await billingutil.balance(app_db, world.org.id)
    rerun = await world.post(f"/extractions/{first}/rerun", json={"template": "invoice", "route": "extract"})
    assert rerun.status_code == 200, rerun.text
    assert await billingutil.balance(app_db, world.org.id) == before - 1
    await process(world, app_db, first, pipelineutil.fake_llm({"extract": ["a"]}))
    first_id = decode_public_id("ext", first)
    runs = [
        (row.entry_type, row.run)
        for row in await billingutil.entries(admin_db, world.org.id)
        if row.extraction_id == first_id
    ]
    assert runs == [("reserve", 1), ("commit", 1), ("reserve", 2), ("commit", 2)]

    # A document deleted before its run finished is not charged.
    queued = await world.upload("born-digital")
    assert await billingutil.balance(app_db, world.org.id) == before - 2
    deleted = await world.client.delete(f"{API}/extractions/{queued}", headers=world.headers)
    assert deleted.status_code == 200, deleted.text
    assert await billingutil.balance(app_db, world.org.id) == before - 1

    # A template test run reserves against its own `tst_` run (D-036).
    created = await world.post("/org/templates", json={"key": "inv2", "copy_of": {"key": "invoice", "built_in": True}})
    assert created.status_code == 201, created.text
    draft = created.json()["draft"]["definition"]
    test = await world.post("/org/templates/inv2/tests", json={"document": first, "definition": draft})
    assert test.status_code == 202, test.text
    test_id = decode_public_id("tst", test.json()["id"])
    charged = [row for row in await billingutil.entries(admin_db, world.org.id) if row.template_test_id == test_id]
    assert [(row.entry_type, row.pages, row.run, row.extraction_id) for row in charged] == [
        ("reserve", -1, None, first_id)
    ]
    from docextract.templates import testing

    await testing.fail_abandoned(app_db, ledger.LedgerCredits(), clock.utcnow() + timedelta(hours=3))
    charged = [row for row in await billingutil.entries(admin_db, world.org.id) if row.template_test_id == test_id]
    assert [row.entry_type for row in charged] == ["reserve", "release"]
    assert await billingutil.balance(app_db, world.org.id) == before - 1


# ---- subscriptions -----------------------------------------------------------------------------------


async def test_checkout_subscribes_and_upgrades_apply_at_once(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = freeze_clock(monkeypatch)
    world = await billingutil.billing_world(make_client, admin_db)
    assert (await world.post("/org/webhooks", json={"url": "https://example.com/h"})).json()["error"]["code"] == (
        "feature_not_in_plan"
    )
    back = await billingutil.checkout(world, "starter")
    assert back == f"/o/{world.org.slug}/billing?checkout=success"
    billing = await billingutil.state(world)
    assert billing["plan"]["plan"] == "starter"
    assert billing["subscription"]["status"] == "active"
    assert billing["subscription"]["interval"] == "month"
    assert billing["credits"]["balance"] == 1000  # Free's pages expired: plan credits don't roll over
    assert billing["plan"]["limits"]["members"] == 3
    org = (await world.get("/org")).json()
    assert org["plan"]["plan"] == "starter"
    assert "webhooks" in org["plan"]["features"]
    assert (await world.post("/org/webhooks", json={"url": "https://example.com/h"})).status_code == 201
    second = await world.post("/org/billing/checkout", json={"plan": "growth", "interval": "month"})
    assert second.json()["error"]["code"] == "subscription_exists"

    # Half-way through the period: Growth applies now with half of the extra 4,000 pages.
    frozen.advance(days=15)
    assert (await login(world.client, world.user.email)).status_code == 200  # the session idled out
    sub = await billingutil.subscription(admin_db, world.org.id)
    span = sub.current_period_end - sub.current_period_start  # type: ignore[operator]
    upgraded = await world.post("/org/billing/change-plan", json={"plan": "growth", "interval": "month"})
    assert upgraded.status_code == 200, upgraded.text
    body = upgraded.json()
    assert (body["plan"]["plan"], body["subscription"]["plan"], body["subscription"]["scheduled_plan"]) == (
        "growth",
        "growth",
        None,
    )
    left = (sub.current_period_end - frozen.now) / span  # type: ignore[operator]
    assert body["credits"]["balance"] == 1000 + int(4000 * left)
    # Upgrading again after a downgrade back and forth doesn't grant twice.
    await world.post("/org/billing/change-plan", json={"plan": "starter", "interval": "month"})
    again = (await world.post("/org/billing/change-plan", json={"plan": "growth", "interval": "month"})).json()
    assert again["credits"]["balance"] == body["credits"]["balance"]
    audit = (await world.get("/org/audit-log")).json()["items"]
    assert "billing.subscription_updated" in {item["action"] for item in audit}


async def test_downgrades_wait_for_the_renewal(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = freeze_clock(monkeypatch)
    world = await billingutil.billing_world(make_client, admin_db)
    await billingutil.checkout(world, "growth")
    down = (await world.post("/org/billing/change-plan", json={"plan": "starter", "interval": "month"})).json()
    assert (down["plan"]["plan"], down["subscription"]["plan"], down["subscription"]["scheduled_plan"]) == (
        "growth",
        "growth",
        "starter",
    )
    assert down["credits"]["balance"] == 5000  # nothing taken back, nothing refunded

    # The renewal: the provider bills Starter for the new period → Starter applies, its pages are granted.
    sub = await billingutil.subscription(admin_db, world.org.id)
    assert sub.current_period_end is not None
    frozen.now = sub.current_period_end + timedelta(minutes=5)
    renewed = billingutil.snapshot_of(
        sub,
        "fake_starter_month",
        current_period_start=sub.current_period_end,
        current_period_end=ledger.add_months(sub.current_period_end, 1),
    )
    assert await billingutil.deliver(world, app_db, renewed) == "processed"
    assert (await login(world.client, world.user.email)).status_code == 200
    after = await billingutil.state(world)
    assert (after["plan"]["plan"], after["subscription"]["scheduled_plan"]) == ("starter", None)
    assert after["credits"]["balance"] == 1000
    expired = [row for row in await billingutil.entries(admin_db, world.org.id) if row.entry_type == "expire"]
    assert sum(-row.pages for row in expired) >= 5000


async def test_cancel_resume_and_cancellation(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    assert (await billingutil.state(world))["credits"]["balance"] == 50  # this month's Free pages
    await billingutil.checkout(world, "starter", "year")
    billing = await billingutil.state(world)
    assert billing["subscription"]["interval"] == "year"
    assert billing["credits"]["balance"] == 1000  # annual plans get their pages monthly (D-037)
    period = datetime.fromisoformat(billing["credits"]["period_end"]) - datetime.fromisoformat(
        billing["credits"]["period_start"]
    )
    assert timedelta(days=27) < period < timedelta(days=32)

    canceled = (await world.post("/org/billing/cancel")).json()
    assert canceled["subscription"]["cancel_at_period_end"] is True
    assert canceled["plan"]["plan"] == "starter"
    resumed = (await world.post("/org/billing/resume")).json()
    assert resumed["subscription"]["cancel_at_period_end"] is False

    sub = await billingutil.subscription(admin_db, world.org.id)
    ended = billingutil.snapshot_of(sub, "fake_starter_year", status="canceled", canceled_at=clock.utcnow())
    assert await billingutil.deliver(world, app_db, ended) == "processed"
    after = await billingutil.state(world)
    assert (after["plan"]["plan"], after["subscription"]) == ("free", None)
    assert after["credits"]["balance"] == 0  # the plan's pages expired; this month's Free pages were used up


async def test_topups_last_twelve_months_and_are_used_last(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    refused = await world.post("/org/billing/topup")
    assert refused.json()["error"]["code"] == "no_subscription"
    await billingutil.checkout(world, "starter")
    await billingutil.checkout(world, topup=True)
    billing = await billingutil.state(world)
    assert billing["credits"]["balance"] == 2000
    lots = billing["credits"]["lots"]
    assert [lot["kind"] for lot in lots] == ["grant", "topup"]  # the plan's pages expire first, so go first
    topup_expiry = datetime.fromisoformat(lots[1]["expires_at"])
    assert timedelta(days=360) < topup_expiry - clock.utcnow() < timedelta(days=370)
    await world.upload("born-digital")
    lots = (await billingutil.state(world))["credits"]["lots"]
    assert [(lot["kind"], lot["remaining"]) for lot in lots] == [("grant", 999), ("topup", 1000)]


async def test_provider_events_apply_once(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    await billingutil.checkout(world, "starter")
    billing = world.app.state.billing
    purchase = TopupPurchase(
        reference=f"txn_{uuid.uuid4().hex}",
        organization_id=world.org.id,
        provider_customer_id=None,
        price_id="fake_starter_topup",
        quantity=2,
        purchased_at=clock.utcnow(),
    )
    event = WebhookEvent("evt_dup_" + uuid.uuid4().hex, "transaction.completed", None, {"x": 1}, topup=purchase)
    outcomes = await asyncio.gather(*(billing.process_event(app_db, event) for _ in range(4)))
    assert sorted(outcomes) == ["duplicate", "duplicate", "duplicate", "processed"]
    assert await billing.process_event(app_db, event) == "duplicate"
    assert (await billingutil.state(world))["credits"]["balance"] == 1000 + 2000
    # The same purchase in another event (a provider retry with a new id) doesn't add pages either.
    other = WebhookEvent("evt_other_" + uuid.uuid4().hex, "transaction.completed", None, {}, topup=purchase)
    assert await billing.process_event(app_db, other) == "processed"
    assert (await billingutil.state(world))["credits"]["balance"] == 3000

    async with admin_db.sessionmaker() as session:
        logged = (
            await session.execute(select(BillingEvent).where(BillingEvent.provider_event_id == event.event_id))
        ).scalar_one()
    assert (logged.outcome, logged.payload) == ("processed", {"x": 1})

    unmatched = WebhookEvent(
        "evt_lost_" + uuid.uuid4().hex,
        "transaction.completed",
        None,
        {},
        topup=TopupPurchase(
            reference="txn_lost",
            organization_id=None,
            provider_customer_id="ctm_nobody",
            price_id="fake_starter_topup",
            quantity=1,
            purchased_at=clock.utcnow(),
        ),
    )
    assert await billing.process_event(app_db, unmatched) == "unmatched"
    unknown = WebhookEvent(
        "evt_price_" + uuid.uuid4().hex,
        "transaction.completed",
        None,
        {},
        topup=TopupPurchase(
            reference="txn_x",
            organization_id=world.org.id,
            provider_customer_id=None,
            price_id="pri_unknown",
            quantity=1,
            purchased_at=clock.utcnow(),
        ),
    )
    assert await billing.process_event(app_db, unknown) == "ignored"


async def test_older_snapshots_are_ignored(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    await billingutil.checkout(world, "starter")
    sub = await billingutil.subscription(admin_db, world.org.id)
    stale = billingutil.snapshot_of(
        sub, "fake_starter_month", status="canceled", updated_at=sub.provider_updated_at - timedelta(minutes=1)
    )  # type: ignore[operator]
    assert await billingutil.deliver(world, app_db, stale) == "processed"
    assert (await billingutil.state(world))["subscription"]["status"] == "active"


async def test_billing_permissions_and_meta(make_client: ClientFactory, admin_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    meta = (await world.client.get(f"{API}/meta")).json()
    assert meta["billing"] == {"enabled": True, "provider": "fake"}
    admin = await join(world, make_client, admin_db, Role.ADMIN)
    assert (await admin.get("/org/billing")).status_code == 200
    assert (await admin.post("/org/billing/checkout", json={"plan": "starter"})).status_code == 403
    developer = await join(world, make_client, admin_db, Role.DEVELOPER)
    assert (await developer.get("/org/billing")).status_code == 403
    portal = await world.post("/org/billing/portal")
    assert portal.json()["error"]["code"] == "no_subscription"
    await billingutil.checkout(world, "starter")
    portal = await world.post("/org/billing/portal")
    assert "/billing/fake/portal?token=" in portal.json()["url"]
    unknown = await world.post("/org/billing/checkout", json={"plan": "enterprise"})
    assert unknown.json()["error"]["code"] == "plan_not_found"


async def test_billing_is_absent_without_a_provider(make_client: ClientFactory, admin_db: Database) -> None:
    from .dashboardutil import make_world

    world = await make_world(make_client, admin_db, role=Role.OWNER)
    assert (await world.get("/org/billing")).status_code == 404
    assert (await world.client.post("/billing/webhooks/paddle", content=b"{}")).status_code == 404
    assert (await world.client.get("/billing/fake/checkout?token=x")).status_code == 404
    assert (await world.client.get(f"{API}/meta")).json()["billing"] == {"enabled": False, "provider": None}
    assert (await world.get("/org")).json()["plan"] is None


async def test_fake_checkout_tokens_are_checked(make_client: ClientFactory, admin_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    assert (await world.client.get("/billing/fake/checkout?token=forged.token")).status_code == 400
    page = await world.client.post("/billing/fake/checkout", data={"token": "nope"})
    assert page.status_code == 400
    started = (await world.post("/org/billing/checkout", json={"plan": "starter"})).json()["url"]
    assert started.startswith("http://localhost:8000/billing/fake/checkout?token=")
    page = await world.client.get(started.removeprefix("http://localhost:8000"))
    assert "Content-Security-Policy" in page.headers
    assert "script-src" not in page.headers["Content-Security-Policy"]


# ---- plan limits ---------------------------------------------------------------------------------------


async def test_free_plan_limits(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    created = await world.post("/org/templates", json={"key": "mine", "copy_of": {"key": "invoice", "built_in": True}})
    assert created.status_code == 403
    assert created.json()["error"]["code"] == "feature_not_in_plan"
    assert created.json()["error"]["feature"] == "custom_templates"
    invited = await world.post("/org/invitations", json={"email": "x@example.com", "role": "reviewer"})
    assert invited.status_code == 403
    assert invited.json()["error"]["limit_name"] == "members"
    retention = await world.client.patch(f"{API}/org/settings", json={"retention_days": 30}, headers=world.headers)
    assert retention.status_code == 403
    assert retention.json()["error"]["limit"] == 7
    settings = (await world.get("/org/settings")).json()
    assert (
        settings["retention"] | {"days": 7, "max_days": 7, "default_days": 7, "allow_forever": False}
        == settings["retention"]
    )
    auto = await world.client.patch(
        f"{API}/org/settings", json={"processing": {"default_template": "auto"}}, headers=world.headers
    )
    assert auto.json()["error"]["code"] == "feature_not_in_plan"

    headers = await _api_key(admin_db, world)
    client = await make_client(app=world.app)
    for field, value, feature in (
        ("template", "auto", "auto_classify"),
        ("webhook_url", "https://e.com/x", "webhooks"),
    ):
        body, content_type = apiutil.multipart(
            [
                (field, None, None, value.encode()),
                ("file", "d.pdf", "application/pdf", pipelineutil.seed_document("born-digital")),
            ]
        )
        refused = await client.post("/v1/extractions", content=body, headers={**headers, "Content-Type": content_type})
        assert refused.status_code == 403, refused.text
        assert (refused.json()["error"]["code"], refused.json()["error"]["feature"]) == ("feature_not_in_plan", feature)

    # One Free organization per owner.
    second = await world.client.post(f"{API}/orgs", json={"name": "Second"})
    assert second.status_code == 403
    assert second.json()["error"]["code"] == "plan_limit_reached"
    # Free organizations process two documents at a time.
    async with pipelineutil.pipeline_resources(world.settings, app_db, pipelineutil.fake_llm()) as res:
        assert await worker.org_concurrency(res, world.org.id) == 2


async def test_starter_limits_and_overrides(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    await billingutil.checkout(world, "starter")
    for key in ("a1", "a2", "a3"):
        created = await world.post("/org/templates", json={"key": key, "copy_of": {"key": "invoice", "built_in": True}})
        assert created.status_code == 201, created.text
    fourth = await world.post("/org/templates", json={"key": "a4", "copy_of": {"key": "invoice", "built_in": True}})
    assert fourth.status_code == 403
    assert fourth.json()["error"]["limit"] == 3
    for email in ("b@example.com", "c@example.com"):
        assert (await world.post("/org/invitations", json={"email": email, "role": "reviewer"})).status_code == 201
    third = await world.post("/org/invitations", json={"email": "d@example.com", "role": "reviewer"})
    assert third.status_code == 403
    assert third.json()["error"]["used"] == 3

    # An operator override lifts the member limit and adds a per-minute request limit.
    async with admin_db.sessionmaker() as session, session.begin():
        organization = await session.get(Organization, world.org.id)
        assert organization is not None
        organization.plan_overrides = {"limits": {"members": None, "requests_per_min": 1}}
    assert (
        await world.post("/org/invitations", json={"email": "d@example.com", "role": "reviewer"})
    ).status_code == 201
    headers = await _api_key(admin_db, world)
    client = await make_client(app=world.app)
    world.app.state.entitlements_cache.forget(world.org.id)
    assert (await client.get("/v1/templates", headers=headers)).status_code == 200
    limited = await client.get("/v1/templates", headers=headers)
    assert (limited.status_code, limited.headers["RateLimit-Limit"]) == (429, "1")


async def test_scale_uploads_jump_the_queue(make_client: ClientFactory, admin_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    await billingutil.checkout(world, "scale")
    upload = await world.upload("born-digital")
    async with admin_db.engine.connect() as connection:
        priority = (
            await connection.execute(
                text("SELECT priority FROM procrastinate_jobs WHERE args->>'extraction_id' = :id"),
                {"id": str(decode_public_id("ext", upload))},
            )
        ).scalar_one()
    assert priority == 10


# ---- scheduled work ------------------------------------------------------------------------------------


async def test_the_sweep_grants_free_months_and_expires_credits(
    admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = await apiutil.create_api_org(admin_db)
    created = datetime(2026, 1, 31, 9, tzinfo=UTC)
    await billingutil.set_created_at(admin_db, org.id, created)
    frozen = freeze_clock(monkeypatch, datetime(2026, 2, 10, tzinfo=UTC))
    await maintenance.sweep_credits(app_db, clock.utcnow())
    assert await billingutil.balance(app_db, org.id) == 50
    frozen.now = datetime(2026, 3, 1, tzinfo=UTC)  # the next anniversary was 28 Feb, 09:00
    report = await maintenance.sweep_credits(app_db, clock.utcnow())
    assert report.errors == 0
    assert await billingutil.balance(app_db, org.id) == 50
    rows = await billingutil.entries(admin_db, org.id)
    assert [(row.entry_type, row.pages, row.reference) for row in rows] == [
        ("grant", 50, "plan:free:2026-01-31T09:00:00Z"),
        ("expire", -50, None),
        ("grant", 50, "plan:free:2026-02-28T09:00:00Z"),
    ]
    await maintenance.sweep_credits(app_db, clock.utcnow())  # idempotent
    assert len(await billingutil.entries(admin_db, org.id)) == 3


async def test_the_ledger_check_reports_violations(admin_db: Database, app_db: Database) -> None:
    org = await apiutil.create_api_org(admin_db)
    extraction = _extraction_row(org.id)
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(extraction)
    credits = ledger.LedgerCredits()
    async with tenant_session(app_db, org.id) as session:
        await credits.reserve(session, org_id=org.id, charge=Charge.extraction(extraction.id, 1), pages=1)
    check = await maintenance.check_ledger(app_db, clock.utcnow() + timedelta(hours=26))
    assert org.id in check.organizations
    assert check.violations.get("unsettled_reservation", 0) >= 1
    async with tenant_session(app_db, org.id) as session:
        await credits.release(session, org_id=org.id, charge=Charge.extraction(extraction.id, 1))
        session.add(
            CreditEntry(id=uuid7(), organization_id=org.id, entry_type="commit", pages=-500, created_at=clock.utcnow())
        )
    check = await maintenance.check_ledger(app_db, clock.utcnow() + timedelta(hours=26))
    assert org.id in check.organizations
    assert check.violations.get("negative_balance", 0) >= 1


async def test_the_ledger_is_append_only(admin_db: Database, app_db: Database) -> None:
    org = await apiutil.create_api_org(admin_db)
    async with tenant_session(app_db, org.id) as session:
        await ledger.ensure_period_grant(session, org.id, clock.utcnow())
    with pytest.raises(Exception, match="permission denied"):
        async with tenant_session(app_db, org.id) as session:
            await session.execute(text("UPDATE credit_ledger SET pages = 1000000"))


async def test_retention_follows_the_plan(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    from docextract.extractions import retention

    org = await apiutil.create_api_org(admin_db)
    extraction = _extraction_row(org.id)
    extraction.status = "completed"
    extraction.created_at = clock.utcnow() - timedelta(days=8)
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(extraction)
    due_without = await retention._due(app_db, clock.utcnow(), 10_000, apply_plans=False)
    due_with = await retention._due(app_db, clock.utcnow(), 10_000, apply_plans=True)
    assert (org.id, extraction.id) not in due_without  # 30 days without billing
    assert (org.id, extraction.id) in due_with  # Free keeps 7


async def test_entitlements_without_billing_are_unlimited(app_db: Database, admin_db: Database) -> None:
    org = await apiutil.create_api_org(admin_db)
    async with tenant_session(app_db, org.id) as session:
        assert await entitlements(session, make_settings(), org.id) is UNLIMITED


async def test_doctor_checks_billing(migrated_database: str) -> None:
    from docextract import doctor
    from docextract.plugins import load_plugins

    async def run(**overrides: object) -> doctor.CheckResult:
        settings = make_settings(**overrides)
        registry = load_plugins(settings)
        results = {result.name: result for result in await doctor.run_doctor(settings, registry)}
        return results["billing"]

    assert (await run()).status is doctor.Status.OK
    fake = await run(billing_provider="fake")
    assert (fake.status, fake.message) == (
        doctor.Status.WARN,
        "fake billing provider: purchases are pretend (development only)",
    )
