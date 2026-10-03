"""Public status (§18 degraded modes): extraction is degraded only when every `extract` route entry is unavailable
(breaker open and not due for a probe, or kill-switched); uploads keep being accepted meanwhile."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
from sqlalchemy import delete

from docextract import clock
from docextract.app import create_app
from docextract.db.engine import Database
from docextract.llm.config import LLMStatus
from docextract.llm.models import ProviderHealth

from .authutil import ClientFactory
from .conftest import make_settings

PRIMARY, FALLBACK = f"p1-{uuid.uuid4().hex[:6]}", f"p2-{uuid.uuid4().hex[:6]}"
ENTRIES = ((PRIMARY, "model-a"), (FALLBACK, "model-b"))


@pytest.fixture
async def health(admin_db: Database) -> AsyncIterator[Database]:
    yield admin_db
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(delete(ProviderHealth).where(ProviderHealth.provider.in_([PRIMARY, FALLBACK])))


async def _set(db: Database, provider: str, model: str, **values: object) -> None:
    now = clock.utcnow()
    async with db.sessionmaker() as session, session.begin():
        await session.merge(
            ProviderHealth(
                provider=provider,
                model=model,
                state=values.get("state", "closed"),
                open_count=1,
                open_until=values.get("open_until"),
                updated_at=now,
                forced_open=values.get("forced_open", False),
            )
        )


async def _status(client: object, app: object) -> dict[str, object]:
    app.state.status_cache = None  # type: ignore[attr-defined]
    response = await client.get("/api/internal/status")  # type: ignore[attr-defined]
    assert response.status_code == 200
    body: dict[str, object] = response.json()
    return body


async def test_extraction_is_degraded_only_when_every_route_entry_is_down(
    make_client: ClientFactory, health: Database
) -> None:
    app = create_app(make_settings())
    client = await make_client(app=app)  # no session: the status is public
    app.state.llm_status = LLMStatus(fake=False, escalate=False, extract_entries=ENTRIES)
    later = clock.utcnow() + timedelta(minutes=5)

    body = await _status(client, app)
    assert (body["status"], body["extraction"]) == ("operational", "operational")
    await _set(health, PRIMARY, "model-a", state="open", open_until=later)
    body = await _status(client, app)
    assert (body["status"], body["extraction"]) == ("operational", "operational")  # the fallback serves

    await _set(health, FALLBACK, "model-b", forced_open=True)  # the operator's kill-switch
    body = await _status(client, app)
    assert (body["status"], body["api"], body["extraction"]) == ("degraded", "operational", "degraded")

    await _set(health, PRIMARY, "model-a", state="open", open_until=clock.utcnow() - timedelta(seconds=1))
    assert (await _status(client, app))["extraction"] == "operational"  # due for a probe
    await _set(health, PRIMARY, "model-a", state="half_open", open_until=later)
    assert (await _status(client, app))["extraction"] == "operational"


async def test_the_answer_is_cached_and_the_fake_provider_is_never_down(
    make_client: ClientFactory, health: Database
) -> None:
    app = create_app(make_settings())
    client = await make_client(app=app)
    app.state.llm_status = LLMStatus(fake=False, escalate=False, extract_entries=ENTRIES[:1])
    assert (await _status(client, app))["extraction"] == "operational"
    await _set(health, PRIMARY, "model-a", forced_open=True)
    cached = await client.get("/api/internal/status")
    assert cached.json()["extraction"] == "operational"  # within the cache window
    assert (await _status(client, app))["extraction"] == "degraded"

    app.state.llm_status = LLMStatus(fake=True, escalate=False)
    assert (await _status(client, app))["extraction"] == "operational"
