"""The operator console (M9, §15.2): platform admins only; business and operations metrics across organizations;
read-only impersonation, credit adjustments, plan overrides, re-queuing failed documents and the provider
kill-switch — each audited in the organization's log and listed in the operator log (D-039)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from docextract import clock
from docextract.analytics.models import UsageDaily
from docextract.audit.models import AuditLogEntry
from docextract.auth.permissions import Role
from docextract.db.engine import Database
from docextract.extractions.models import Extraction
from docextract.ids import decode_public_id, encode_public_id, uuid7
from docextract.llm.breakers import BreakerBoard, PostgresBreakerStore
from docextract.llm.models import LlmCall

from . import billingutil
from .authutil import API, ClientFactory, browser, create_user, freeze_clock, login
from .dashboardutil import World, make_world, process


async def operator(make_client: ClientFactory, admin_db: Database, world: World) -> httpx.AsyncClient:
    user = await create_user(admin_db, name="Op Erator", platform_admin=True)
    client = await browser(make_client, app=world.app)
    assert (await login(client, user.email)).status_code == 200
    return client


async def _org_log(admin_db: Database, org_id: Any) -> list[str]:
    async with admin_db.sessionmaker() as session:
        return list(
            (
                await session.execute(
                    select(AuditLogEntry.action)
                    .where(AuditLogEntry.organization_id == org_id, AuditLogEntry.action.like("operator.%"))
                    .order_by(AuditLogEntry.id)
                )
            ).scalars()
        )


async def test_only_platform_admins(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.OWNER)
    for path in ("/admin/business", "/admin/operations", "/admin/orgs", "/admin/log"):
        assert (await world.client.get(f"{API}{path}")).status_code == 404
    op = await operator(make_client, admin_db, world)
    for path in ("/admin/business", "/admin/operations", "/admin/orgs", "/admin/log"):
        response = await op.get(f"{API}{path}")
        assert response.status_code == 200, (path, response.text)
    assert (await op.get(f"{API}/admin/orgs/org_nope")).status_code == 404


async def test_business_metrics(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    starter = await billingutil.billing_world(make_client, admin_db)
    growth = await billingutil.billing_world(make_client, admin_db)
    op = await operator(make_client, admin_db, starter)
    before = (await op.get(f"{API}/admin/business")).json()
    await billingutil.checkout(starter, "starter")
    await billingutil.checkout(growth, "growth", "year")
    async with admin_db.sessionmaker() as session, session.begin():
        today = clock.utcnow().date()
        session.add(
            UsageDaily(organization_id=starter.org.id, date=today, documents=5, pages=900, llm_cost_usd=Decimal("12"))
        )
        session.add(
            UsageDaily(organization_id=growth.org.id, date=today, documents=2, pages=10, llm_cost_usd=Decimal("1"))
        )

    business = (await op.get(f"{API}/admin/business")).json()
    # Starter monthly $19 + Growth annual $790 / 12 = $65.83…
    assert Decimal(business["mrr_usd"]) - Decimal(before["mrr_usd"]) == Decimal("84.83")
    assert business["active_subscriptions"] >= 2
    assert business["created_30d"] >= 2
    assert business["converted_30d"] >= 2
    top = {item["slug"]: item for item in business["top_by_pages"]}
    assert top[starter.org.slug]["pages"] >= 900
    margins = {item["slug"]: item for item in business["margins"]}
    assert margins[starter.org.slug]["flagged"] is True  # $12 of LLM cost on $19 + top-ups
    assert margins[starter.org.slug]["revenue_usd"] == "19.00"
    assert margins[growth.org.slug]["flagged"] is False
    assert {item["plan"] for item in business["by_plan"]} >= {"starter", "growth"}


async def test_operations_metrics(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    failed = await world.upload("encrypted-pdf")
    await process(world, app_db, failed)
    now = clock.utcnow()
    async with admin_db.sessionmaker() as session, session.begin():
        extraction_id = decode_public_id("ext", failed)
        for latency, status, depth in ((100, "ok", 0), (300, "ok", 1), (900, "error", 0)):
            session.add(
                LlmCall(
                    id=uuid7(),
                    organization_id=world.org.id,
                    extraction_id=extraction_id,
                    purpose="extract",
                    provider="opsprov",
                    model="m-1",
                    attempt=1,
                    fallback_depth=depth,
                    status=status,
                    input_tokens=1,
                    output_tokens=1,
                    reasoning_tokens=0,
                    cached_tokens=0,
                    latency_ms=latency,
                    cost_usd=Decimal("0.01"),
                    prompt_version=1,
                    created_at=now,
                )
            )
    op = await operator(make_client, admin_db, world)
    operations = (await op.get(f"{API}/admin/operations")).json()
    assert {"queue", "ready", "scheduled", "running", "oldest_ready_s"} <= set(operations["queues"][0])
    failures = {item["code"]: item["count"] for item in operations["failures_24h"]}
    assert failures.get("pdf_encrypted", 0) >= 1
    model = next(item for item in operations["llm_last_hour"] if item["provider"] == "opsprov")
    assert (model["calls"], model["errors"], model["fallbacks"]) == (3, 1, 1)
    assert model["p50_ms"] == 300
    assert {"today_usd", "average_7d_usd", "spike"} == set(operations["spend"])
    assert {"succeeded", "failed", "pending"} == set(operations["webhooks_24h"])


async def test_impersonation_is_read_only_and_audited(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = freeze_clock(monkeypatch)
    world = await make_world(make_client, admin_db, role=Role.OWNER)
    op = await operator(make_client, admin_db, world)
    headers = {"X-DocExtract-Org": world.org.slug}
    assert (await op.get(f"{API}/org", headers=headers)).status_code == 404  # not a member

    found = (await op.get(f"{API}/admin/orgs", params={"q": world.org.slug})).json()
    assert [item["slug"] for item in found] == [world.org.slug]
    org_id = found[0]["id"]
    detail = (await op.get(f"{API}/admin/orgs/{org_id}")).json()
    assert (detail["members"], detail["plan"], detail["billing"]) == (1, "free", False)

    started = await op.post(f"{API}/admin/orgs/{org_id}/impersonate")
    assert started.status_code == 200, started.text
    assert started.json()["slug"] == world.org.slug
    viewed = (await op.get(f"{API}/org", headers=headers)).json()
    assert (viewed["read_only"], viewed["role"]) == (True, "owner")
    assert (await op.get(f"{API}/extractions", headers=headers)).status_code == 200
    assert (await op.get(f"{API}/org/settings", headers=headers)).status_code == 200
    refused = await op.patch(f"{API}/org/settings", headers=headers, json={"retention_days": 10})
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "read_only")
    refused = await op.post(f"{API}/org/api-keys", headers=headers, json={"name": "x", "mode": "live"})
    assert refused.status_code == 403
    # Other organizations stay out of reach.
    other = await make_world(make_client, admin_db)
    assert (await op.get(f"{API}/org", headers={"X-DocExtract-Org": other.org.slug})).status_code == 404

    # The organization sees it in its own audit log, with the operator's email.
    log = (await world.get("/org/audit-log")).json()["items"]
    started_entry = next(item for item in log if item["action"] == "operator.impersonation_started")
    assert started_entry["meta"]["operator"].endswith("@example.com")

    frozen.advance(minutes=61)
    assert (await op.get(f"{API}/org", headers=headers)).status_code == 404  # an hour later it's over

    await op.post(f"{API}/admin/orgs/{org_id}/impersonate")
    assert (await op.delete(f"{API}/admin/impersonation")).status_code == 200
    assert (await op.get(f"{API}/org", headers=headers)).status_code == 404
    assert await _org_log(admin_db, world.org.id) == [
        "operator.impersonation_started",
        "operator.impersonation_started",
        "operator.impersonation_ended",
    ]


async def test_credits_and_plans(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    assert (await billingutil.state(world))["credits"]["balance"] == 50
    op = await operator(make_client, admin_db, world)
    org_id = encode_public_id("org", world.org.id)

    added = await op.post(f"{API}/admin/orgs/{org_id}/credits", json={"pages": 500, "note": "Goodwill after outage"})
    assert added.status_code == 200, added.text
    assert added.json() == {"balance": 550}
    taken = await op.post(f"{API}/admin/orgs/{org_id}/credits", json={"pages": -600, "note": "Correction"})
    assert taken.json() == {"balance": -50}
    assert (
        await op.post(f"{API}/admin/orgs/{org_id}/credits", json={"pages": 0, "note": "nothing"})
    ).status_code == 400
    history = (await world.get("/org/billing/ledger")).json()["items"]
    assert [(item["type"], item["note"]) for item in history[:2]] == [
        ("adjust", "Correction"),
        ("adjust", "Correction"),
    ]

    enterprise = {
        "plan": "enterprise",
        "overrides": {
            "included_pages": 120000,
            "limits": {"members": 400, "concurrency": 80},
            "monthly_price_usd": "2500",
        },
    }
    assert (await op.put(f"{API}/admin/orgs/{org_id}/plan", json=enterprise)).status_code == 200
    org = (await world.get("/org")).json()
    assert org["plan"]["plan"] == "enterprise"
    assert (org["plan"]["limits"]["members"], org["plan"]["limits"]["concurrency"]) == (400, 80)
    assert "sso" in org["plan"]["features"]
    assert (await billingutil.state(world))["credits"]["included_pages"] == 120000
    business = (await op.get(f"{API}/admin/business")).json()
    assert {item["slug"]: item for item in business["margins"]}[world.org.slug]["revenue_usd"] == "2500.00"

    for bad in (
        {"plan": "platinum"},
        {"plan": "growth", "overrides": {"limits": {"seats": 3}}},
        {"plan": "growth", "overrides": {"features": ["teleport"]}},
        {"plan": "growth", "overrides": {"monthly_price_usd": "lots"}},
    ):
        response = await op.put(f"{API}/admin/orgs/{org_id}/plan", json=bad)
        assert response.status_code in (400, 404), (bad, response.text)
    assert await _org_log(admin_db, world.org.id) == [
        "operator.credits_adjusted",
        "operator.credits_adjusted",
        "operator.plan_changed",
    ]


async def test_requeue_failed_documents(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.OWNER)
    failed = await world.upload("encrypted-pdf")
    await process(world, app_db, failed)
    done = await world.upload("born-digital", template="invoice")
    op = await operator(make_client, admin_db, world)
    org_id = encode_public_id("org", world.org.id)
    assert (await op.post(f"{API}/admin/requeue", json={})).status_code == 400  # a failure code is required

    result = (await op.post(f"{API}/admin/orgs/{org_id}/requeue", json={"failure_code": "pdf_encrypted"})).json()
    assert result == {"requeued": [failed], "skipped": []}
    async with admin_db.sessionmaker() as session:
        row = (
            await session.execute(select(Extraction).where(Extraction.id == decode_public_id("ext", failed)))
        ).scalar_one()
    assert (row.status, row.run) == ("queued", 2)
    assert done not in result["requeued"]
    assert await _org_log(admin_db, world.org.id) == ["operator.extraction_requeued"]
    log = (await world.get("/org/audit-log")).json()["items"]
    rerun = next(item for item in log if item["action"] == "extraction.rerun")
    assert rerun["meta"]["run"] == 2


async def test_the_kill_switch(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    op = await operator(make_client, admin_db, world)
    board = BreakerBoard(PostgresBreakerStore(app_db))
    breaker = board.get("killprov", "km-1")
    assert await breaker.acquire() is not None

    forced = await op.post(
        f"{API}/admin/providers/force", json={"provider": "killprov", "model": "km-1", "open": True, "reason": "bad"}
    )
    assert forced.status_code == 200
    fresh = BreakerBoard(PostgresBreakerStore(app_db)).get("killprov", "km-1")
    assert await fresh.acquire() is None  # skipped in every route
    breakers = (await op.get(f"{API}/admin/operations")).json()["breakers"]
    row = next(item for item in breakers if item["provider"] == "killprov")
    assert (row["forced_open"], row["forced_reason"]) == (True, "bad")

    await op.post(f"{API}/admin/providers/force", json={"provider": "killprov", "model": "km-1", "open": False})
    again = BreakerBoard(PostgresBreakerStore(app_db)).get("killprov", "km-1")
    assert await again.acquire() is not None
    log = (await op.get(f"{API}/admin/log", params={"limit": 2})).json()
    assert [item["action"] for item in log["items"]] == ["operator.provider_released", "operator.provider_forced_open"]
    assert log["items"][1]["meta"]["provider"] == "killprov"
    assert log["items"][1]["organization"] is None
    assert log["next_cursor"]
    older = (await op.get(f"{API}/admin/log", params={"cursor": log["next_cursor"], "limit": 200})).json()
    assert all(item["id"] != log["items"][0]["id"] for item in older["items"])
