"""The BYO-LLM add-on (§14.2, D-038 → M10) on the fake billing provider: it needs an active self-serve subscription
and one of the organization's own LLM keys; turning it on gives `byo_llm`, forces "only our keys", is mirrored into
`subscriptions.addons` and audited; MRR counts the discount."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from docextract import clock
from docextract.admin.metrics import business, monthly_value
from docextract.audit.models import AuditLogEntry
from docextract.billing.models import Plan
from docextract.db.engine import Database
from docextract.llm import credential_routes

from . import billingutil
from .authutil import ClientFactory


@pytest.fixture(autouse=True)
def _no_provider_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_probe(config: Any, provider: str, api_key: str, base_url: str | None, **_: object) -> None:
        return None

    monkeypatch.setattr(credential_routes, "probe_key", fake_probe)


async def test_the_byo_llm_addon(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await billingutil.billing_world(make_client, admin_db)
    free = await billingutil.state(world)
    assert [(a["key"], a["active"], a["available"]) for a in free["addons"]] == [("byo_llm", False, False)]
    assert (await world.post("/org/billing/addons/byo_llm", json={"enabled": True})).status_code == 409

    await billingutil.checkout(world, "growth")
    growth = await billingutil.state(world)
    addon = growth["addons"][0]
    assert (addon["available"], addon["active"], addon["discount_percent"]) == (True, False, "40")
    without_keys = await world.post("/org/billing/addons/byo_llm", json={"enabled": True})
    assert without_keys.status_code == 409
    assert without_keys.json()["error"]["code"] == "llm_keys_required"

    saved = await world.client.put(
        "/api/internal/org/llm-keys/openai", json={"api_key": "sk-org-0123456789abcd"}, headers=world.headers
    )
    assert saved.json()["available"] is False  # Growth has no `byo_llm` by itself
    turned_on = await world.post("/org/billing/addons/byo_llm", json={"enabled": True})
    assert turned_on.status_code == 200, turned_on.text
    assert turned_on.json()["addons"][0]["active"] is True
    assert "byo_llm" in turned_on.json()["plan"]["features"]
    keys = (await world.get("/org/llm-keys")).json()
    assert (keys["available"], keys["keys_only"], keys["keys_only_forced"]) == (True, True, True)
    subscription = await billingutil.subscription(admin_db, world.org.id)
    assert subscription.addons == ["byo_llm"]

    # MRR counts the discount: Growth at $79 → $47.40.
    async with admin_db.sessionmaker() as session:
        growth_plan = (await session.execute(select(Plan).where(Plan.key == "growth"))).scalar_one()
        report = await business(session, clock.utcnow(), {"byo_llm": Decimal(40)})
    assert monthly_value(growth_plan, "month", None, Decimal(40)) == Decimal("47.40")
    assert next(entry for entry in report.by_plan if entry.plan == "growth").mrr_usd >= Decimal("47.40")

    turned_off = await world.post("/org/billing/addons/byo_llm", json={"enabled": False})
    assert turned_off.json()["addons"][0]["active"] is False
    assert "byo_llm" not in turned_off.json()["plan"]["features"]
    async with admin_db.sessionmaker() as session:
        actions = set(
            (
                await session.execute(select(AuditLogEntry.action).where(AuditLogEntry.organization_id == world.org.id))
            ).scalars()
        )
    assert {"billing.addon_enabled", "billing.addon_disabled", "llm_key.saved"} <= actions
