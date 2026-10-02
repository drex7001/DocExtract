"""An organization's own LLM keys (§10.3, M10): the router uses its key for every declared entry of that provider type
(also ones the platform has no key for), the platform's keys for the rest unless "only our keys"; calls on its keys
never touch the shared breakers (only the kill-switch stops them), are flagged in `llm_calls` and their cost is kept
apart for operator margins. Keys are tested before saving, stored encrypted and gated by `byo_llm`."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from docextract.analytics.models import UsageDaily
from docextract.db.engine import Database
from docextract.ids import decode_public_id
from docextract.llm import byo as byo_module
from docextract.llm import credential_routes
from docextract.llm.base import ProviderAuthError, ProviderSpec, Usage
from docextract.llm.breakers import BreakerBoard, Health, MemoryBreakerStore, State
from docextract.llm.byo import CredentialError
from docextract.llm.config import LLMConfig, ModelPrice, Policy, Pricing, RouteEntry
from docextract.llm.models import LlmCredential
from docextract.llm.providers.fake import FakeProvider, FakeReply
from docextract.llm.router import Budget, OrgKeys, Router
from docextract.llm.runtime import LLMRuntime

from . import pipelineutil
from .authutil import ClientFactory
from .dashboardutil import make_world
from .test_router import GOOD, REQUEST, accept

PRICE = ModelPrice(input=Decimal(1), output=Decimal(10))


def _config(platform: list[str], declared: list[str], *, types: dict[str, str] | None = None) -> LLMConfig:
    names = sorted(set(platform) | set(declared))
    return LLMConfig(
        providers={name: ProviderSpec(name, (types or {}).get(name, "openai")) for name in names},
        routes={"extract": tuple(RouteEntry(provider=n, model=f"m-{n}") for n in platform)},  # type: ignore[dict-item]
        declared={"extract": tuple(RouteEntry(provider=n, model=f"m-{n}") for n in declared)},  # type: ignore[dict-item]
        policy=Policy(per_document_cost_cap_usd=None),
        pricing=Pricing({name: {f"m-{name}": PRICE} for name in names}),
        certified_models_only=False,
    )


async def _no_sleep(seconds: float) -> None:
    return None


def _router(platform: list[str], declared: list[str], store: MemoryBreakerStore | None = None) -> Router:
    config = _config(platform, declared)
    providers = {name: FakeProvider(name) for name in platform}
    return Router(config, providers, BreakerBoard(store or MemoryBreakerStore()), sleep=_no_sleep)


async def test_org_keys_replace_and_extend_the_platform_route() -> None:
    router = _router(["a", "b"], ["a", "b", "c"])
    own_a, own_c = FakeProvider("a"), FakeProvider("c")
    org = router.for_org(OrgKeys({"a": own_a, "c": own_c}))
    assert [(entry.provider, byo) for entry, byo in org.entries("extract")] == [("a", True), ("b", False), ("c", True)]
    own_a.queue("extract", FakeReply(GOOD))
    outcome = await org.run("extract", REQUEST, accept, Budget(None))
    assert outcome.success is not None
    assert (outcome.success.provider, outcome.success.byo) == ("a", True)
    assert [call.byo for call in outcome.calls] == [True]
    assert router.providers["a"].requests == []  # type: ignore[attr-defined]
    assert outcome.byo_cost == outcome.cost

    only = router.for_org(OrgKeys({"c": own_c}, keys_only=True))
    assert [(entry.provider, byo) for entry, byo in only.entries("extract")] == [("c", True)]
    nothing = router.for_org(OrgKeys({}, keys_only=True))
    empty = await nothing.run("extract", REQUEST, accept, Budget(None))
    assert empty.failure is not None
    assert (empty.failure.reason, "own LLM keys" in empty.failure.detail) == ("empty", True)
    assert not nothing.has_route("extract")
    assert router.for_org(None) is router


async def test_org_key_failures_never_open_the_shared_breaker() -> None:
    store = MemoryBreakerStore()
    router = _router(["a"], ["a"], store)
    own = FakeProvider("a")
    org = router.for_org(OrgKeys({"a": own}))
    for _ in range(8):  # more than enough consecutive failures to open a breaker
        own.queue("extract", ProviderAuthError("revoked"))
        outcome = await org.run("extract", REQUEST, accept, Budget(None))
        assert outcome.success is None
    assert router.breakers.get("a", "m-a").state == State.CLOSED
    assert await store.load("a", "m-a") is None  # nothing recorded for everyone else

    # The operator's kill-switch still applies.
    await store.save(Health("a", "m-a", forced_open=True, updated_at=datetime.now(UTC)))
    killed = _router(["a"], ["a"], store).for_org(OrgKeys({"a": FakeProvider("a")}))
    outcome = await killed.run("extract", REQUEST, accept, Budget(None))
    assert [call.error_class for call in outcome.calls] == ["circuit_open"]


# ---- the dashboard API and the pipeline ------------------------------------------------------------------


@pytest.fixture
def probe(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """No real provider is called: record what would have been tested; `bad-…` keys are refused."""
    probed: list[tuple[str, str]] = []

    async def fake_probe(config: Any, provider: str, api_key: str, base_url: str | None, **_: object) -> None:
        probed.append((provider, api_key))
        if api_key.startswith("bad-"):
            raise CredentialError(f"{provider} refused the key (auth): invalid key")

    monkeypatch.setattr(credential_routes, "probe_key", fake_probe)
    return probed


async def test_saving_testing_and_removing_keys(
    make_client: ClientFactory, admin_db: Database, probe: list[tuple[str, str]]
) -> None:
    world = await make_world(make_client, admin_db, role="owner")
    initial = (await world.get("/org/llm-keys")).json()
    assert (initial["keys"], initial["keys_only"], initial["available"]) == ([], False, True)
    assert "openai" in initial["providers"]

    refused = await world.client.put(
        "/api/internal/org/llm-keys/openai", json={"api_key": "bad-key-123456"}, headers=world.headers
    )
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "llm_key_check_failed"
    saved = await world.client.put(
        "/api/internal/org/llm-keys/openai",
        json={"api_key": "sk-test-0123456789abcd", "base_url": "https://gateway.example.com/v1"},
        headers=world.headers,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["keys"] == [
        {
            "provider": "openai",
            "key_hint": "abcd",
            "base_url": "https://gateway.example.com/v1",
            "verified_at": saved.json()["keys"][0]["verified_at"],
        }
    ]
    assert probe[-1] == ("openai", "sk-test-0123456789abcd")
    base_url_elsewhere = await world.client.put(
        "/api/internal/org/llm-keys/anthropic",
        json={"api_key": "sk-ant-0123456789", "base_url": "https://gateway.example.com"},
        headers=world.headers,
    )
    assert base_url_elsewhere.status_code == 400
    async with admin_db.sessionmaker() as session:
        row = (
            await session.execute(select(LlmCredential).where(LlmCredential.organization_id == world.org.id))
        ).scalar_one()
        assert b"sk-test-0123456789abcd" not in row.api_key_enc

    only = await world.client.patch("/api/internal/org/llm-keys", json={"keys_only": True}, headers=world.headers)
    assert only.json()["keys_only"] is True
    assert (await world.client.delete("/api/internal/org/llm-keys/openai", headers=world.headers)).status_code == 200
    assert (await world.get("/org/llm-keys")).json()["keys"] == []


async def test_keys_follow_the_plan(make_client: ClientFactory, admin_db: Database, probe: object) -> None:
    """With billing, keys can be saved on any plan (ready for the add-on) but are used only with `byo_llm`."""
    world = await make_world(make_client, admin_db, role="owner", billing_provider="fake")
    saved = await world.client.put(
        "/api/internal/org/llm-keys/openai", json={"api_key": "sk-test-0123456789abcd"}, headers=world.headers
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["available"] is False
    refused = await world.client.patch("/api/internal/org/llm-keys", json={"keys_only": True}, headers=world.headers)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "feature_not_in_plan"


def _byo_runtime() -> pipelineutil.FakeLLM:
    """The platform's route `a` (an OpenAI-type instance answered by a Fake provider)."""
    config = _config(["a"], ["a"])
    config = LLMConfig(
        providers=config.providers,
        routes={"classify": config.route("extract"), "extract": config.route("extract")},
        declared={"classify": config.route("extract"), "extract": config.route("extract")},
        policy=config.policy,
        pricing=config.pricing,
        certified_models_only=False,
    )
    providers = {"a": FakeProvider("a", canned_dir=pipelineutil.SEED_FIXTURES_DIR)}
    breakers = BreakerBoard(MemoryBreakerStore())
    return pipelineutil.FakeLLM(
        LLMRuntime(config, dict(providers), breakers, Router(config, providers, breakers, sleep=_no_sleep))
    )


async def test_the_pipeline_runs_on_the_organizations_key(
    make_client: ClientFactory,
    admin_db: Database,
    app_db: Database,
    probe: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[tuple[str, str]] = []

    def build(spec: ProviderSpec, api_key: str, base_url: str | None, **_: object) -> FakeProvider:
        built.append((spec.name, api_key))
        provider = FakeProvider(spec.name, canned_dir=pipelineutil.SEED_FIXTURES_DIR)
        reply = FakeReply(pipelineutil.seed_expected("born-digital"), usage=Usage(input_tokens=2000, output_tokens=300))
        provider.queue("extract", reply)
        return provider

    monkeypatch.setattr(byo_module, "build_byo_provider", build)
    world = await make_world(make_client, admin_db, role="owner")
    saved = await world.client.put(
        "/api/internal/org/llm-keys/openai", json={"api_key": "sk-org-0123456789abcd"}, headers=world.headers
    )
    assert saved.status_code == 200, saved.text
    llm = _byo_runtime()
    public_id = await world.upload(case="born-digital", template="invoice")
    async with pipelineutil.pipeline_resources(world.settings, app_db, llm) as res:
        await pipelineutil.run_pipeline(res, world.org.id, decode_public_id("ext", public_id))
    assert built == [("a", "sk-org-0123456789abcd")]
    assert llm.provider("a").requests == []  # the platform's key was never used
    row = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", public_id))
    assert row.status in ("completed", "needs_review")
    calls = await pipelineutil.calls_of(admin_db, row.id)
    assert calls
    assert all(call.byo for call in calls)
    async with admin_db.sessionmaker() as session:
        usage = (
            await session.execute(select(UsageDaily).where(UsageDaily.organization_id == world.org.id))
        ).scalar_one()
    assert usage.byo_llm_cost_usd == usage.llm_cost_usd > 0

    # "Only our keys" without a key for the route: failed at once, `provider_unavailable`.
    await world.client.patch("/api/internal/org/llm-keys", json={"keys_only": True}, headers=world.headers)
    await world.client.delete("/api/internal/org/llm-keys/openai", headers=world.headers)
    second = await world.upload(case="born-digital", template="invoice")
    async with pipelineutil.pipeline_resources(world.settings, app_db, llm) as res:
        await pipelineutil.run_pipeline(res, world.org.id, decode_public_id("ext", second))
    failed = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", second))
    assert (failed.status, failed.failure_code) == ("failed", "provider_unavailable")
    assert "LLM keys" in (failed.failure_message or "")
    assert llm.provider("a").requests == []
