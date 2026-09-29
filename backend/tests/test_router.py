"""The router (§10.4): fallback, in-provider retries for transient errors only, repair, breakers,
budget. Providers are scripted Fake providers; nothing sleeps."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from docextract.llm import router as router_module
from docextract.llm.base import (
    ExtractionRequest,
    ProviderAuthError,
    ProviderInvalidRequestError,
    ProviderRefusalError,
    ProviderServerError,
    ProviderSpec,
    ProviderTimeoutError,
    Usage,
)
from docextract.llm.breakers import BreakerBoard, Health, MemoryBreakerStore, State
from docextract.llm.config import LLMConfig, ModelPrice, Policy, Pricing, RouteEntry
from docextract.llm.providers.fake import FakeProvider, FakeReply
from docextract.llm.router import RETRY_DELAYS_S, Budget, OutputRejectedError, Router
from docextract.templates.validation import conform

from . import pipelineutil

GOOD = {"total": Decimal("12.50")}
REQUEST = ExtractionRequest(
    system="system", prompt="prompt", pages=(), schema=pipelineutil.TOTAL_SCHEMA, schema_name="extraction", model=""
)


def accept(parsed: Any) -> dict[str, Any]:
    problems = conform(pipelineutil.TOTAL_DEFINITION, parsed)
    if problems:
        raise OutputRejectedError(problems)
    return parsed  # type: ignore[no-any-return]


class Harness:
    def __init__(self, names: list[str], *, depth: int = 2, cap: str | None = "0.05", prices: bool = False) -> None:
        self.providers = {name: FakeProvider(name) for name in names}
        routes = {"extract": tuple(RouteEntry(provider=name, model=f"m-{name}") for name in names)}
        price = ModelPrice(input=Decimal(1), output=Decimal(10))
        self.config = LLMConfig(
            providers={name: ProviderSpec(name, "fake") for name in names},
            routes=routes,  # type: ignore[arg-type]
            policy=Policy(max_fallback_depth=depth, per_document_cost_cap_usd=Decimal(cap) if cap else None),
            pricing=Pricing({name: {f"m-{name}": price} for name in names} if prices else {}),
            certified_models_only=False,
        )
        self.store = MemoryBreakerStore()
        self.sleeps: list[float] = []

        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)

        self.router = Router(self.config, self.providers, BreakerBoard(self.store), sleep=sleep, rng=lambda: 0.5)

    def budget(self) -> Budget:
        return Budget(self.config.policy.per_document_cost_cap_usd)

    async def run(self, budget: Budget | None = None) -> Any:
        return await self.router.run("extract", REQUEST, accept, budget or self.budget())


async def test_first_entry_answers() -> None:
    harness = Harness(["a", "b"])
    harness.providers["a"].queue("extract", FakeReply(GOOD, usage=Usage(input_tokens=100, output_tokens=10)))
    outcome = await harness.run()
    assert outcome.success is not None
    assert (outcome.success.provider, outcome.success.model, outcome.success.fallback_depth) == ("a", "m-a", 0)
    assert outcome.success.data == GOOD
    assert [(c.provider, c.attempt, c.status) for c in outcome.calls] == [("a", 1, "ok")]
    assert outcome.calls[0].usage.input_tokens == 100
    assert harness.providers["b"].requests == []
    # The entry's model, timeout and output budget come from llm.yaml, not from the caller.
    sent = harness.providers["a"].requests[0]
    assert (sent.model, sent.timeout_s, sent.purpose) == ("m-a", 60, "extract")


async def test_timeouts_are_retried_twice_then_fall_back() -> None:
    harness = Harness(["a", "b"])
    harness.providers["a"].queue("extract", *(ProviderTimeoutError("slow") for _ in range(3)))
    harness.providers["b"].queue("extract", FakeReply(GOOD))
    outcome = await harness.run()
    assert outcome.success is not None
    assert outcome.success.provider == "b"
    assert outcome.success.fallback_depth == 1
    assert [(c.provider, c.attempt, c.status, c.error_class) for c in outcome.calls] == [
        ("a", 1, "error", "timeout"),
        ("a", 2, "error", "timeout"),
        ("a", 3, "error", "timeout"),
        ("b", 1, "ok", None),
    ]
    assert harness.sleeps == list(RETRY_DELAYS_S)  # 1 s then 3 s (jitter is ±25 %; rng 0.5 → none)


async def test_retry_delays_have_jitter() -> None:
    harness = Harness(["a"])
    low = Router(harness.config, harness.providers, BreakerBoard(MemoryBreakerStore()), rng=lambda: 0.0)
    high = Router(harness.config, harness.providers, BreakerBoard(MemoryBreakerStore()), rng=lambda: 1.0)
    assert low._delay(0) == pytest.approx(0.75)
    assert high._delay(1) == pytest.approx(3.75)


async def test_a_transient_error_then_success_stays_on_the_primary() -> None:
    harness = Harness(["a", "b"])
    harness.providers["a"].queue("extract", ProviderServerError("502"), FakeReply(GOOD))
    outcome = await harness.run()
    assert outcome.success is not None
    assert outcome.success.provider == "a"
    assert outcome.success.fallback_depth == 0
    assert len(harness.sleeps) == 1


async def test_auth_errors_skip_retries_alert_and_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = Harness(["a", "b"])
    harness.providers["a"].queue("extract", ProviderAuthError("401: invalid key", status_code=401))
    harness.providers["b"].queue("extract", FakeReply(GOOD))
    logged: list[tuple[str, str]] = []

    class Log:
        def warning(self, event: str, **fields: Any) -> None:
            logged.append(("warning", event))

        def error(self, event: str, **fields: Any) -> None:
            logged.append(("error", event))

    monkeypatch.setattr(router_module, "log", Log())
    outcome = await harness.run()
    assert outcome.success is not None
    assert outcome.success.provider == "b"
    assert harness.sleeps == []
    assert [c.error_class for c in outcome.calls] == ["auth", None]
    assert ("error", "llm_auth_error") in logged, "an auth error must raise an ops alert (error log)"


async def test_invalid_output_is_repaired_once_in_the_same_provider() -> None:
    harness = Harness(["a", "b"])
    harness.providers["a"].queue("extract", FakeReply({"total": "twelve"}), FakeReply(GOOD))
    outcome = await harness.run()
    assert outcome.success is not None
    assert (outcome.success.provider, outcome.success.fallback_depth) == ("a", 0)
    assert [(c.attempt, c.status, c.error_class) for c in outcome.calls] == [
        (1, "error", "schema_invalid"),
        (2, "ok", None),
    ]
    repair = harness.providers["a"].requests[1].feedback
    assert repair is not None
    assert "total: expected a number" in repair
    assert '"twelve"' in repair  # the rejected answer is quoted back


async def test_invalid_output_after_repair_falls_back() -> None:
    harness = Harness(["a", "b"])
    harness.providers["a"].queue("extract", FakeReply(json_text="not json"), FakeReply({"unknown": 1}))
    harness.providers["b"].queue("extract", FakeReply(GOOD))
    outcome = await harness.run()
    assert outcome.success is not None
    assert outcome.success.provider == "b"
    first_repair = harness.providers["a"].requests[1].feedback or ""
    assert "not valid JSON" in first_repair


async def test_every_provider_down_is_unavailable_not_failed() -> None:
    harness = Harness(["a", "b", "c"])
    for name in ("a", "b", "c"):
        harness.providers[name].queue("extract", *(ProviderServerError("503") for _ in range(3)))
    outcome = await harness.run()
    assert outcome.success is None
    assert outcome.failure is not None
    assert outcome.failure.reason == "unavailable"
    assert len(outcome.calls) == 9


async def test_deterministic_failures_everywhere_fail_the_route() -> None:
    harness = Harness(["a", "b"])
    harness.providers["a"].queue("extract", ProviderRefusalError("refused"))
    harness.providers["b"].queue("extract", ProviderInvalidRequestError("400: bad image"))
    outcome = await harness.run()
    assert outcome.failure is not None
    assert outcome.failure.reason == "deterministic"
    assert harness.sleeps == []
    # A mix with one unavailable entry is still "unavailable": the job waits rather than fails.
    harness = Harness(["a", "b"])
    harness.providers["a"].queue("extract", ProviderRefusalError("refused"))
    harness.providers["b"].queue("extract", *(ProviderTimeoutError("slow") for _ in range(3)))
    assert (await harness.run()).failure.reason == "unavailable"


async def test_max_fallback_depth_limits_the_entries_tried() -> None:
    harness = Harness(["a", "b", "c"], depth=1)
    harness.providers["a"].queue("extract", ProviderRefusalError("no"))
    harness.providers["b"].queue("extract", ProviderRefusalError("no"))
    harness.providers["c"].queue("extract", FakeReply(GOOD))
    outcome = await harness.run()
    assert outcome.failure is not None
    assert harness.providers["c"].requests == []


async def test_the_cost_cap_stops_fallback() -> None:
    harness = Harness(["a", "b"], cap="0.001", prices=True)
    # 1,000 output tokens at $10/M = $0.01, over the $0.001 cap: nothing more may be called.
    harness.providers["a"].queue(
        "extract", ProviderRefusalError("no", usage=Usage(input_tokens=10, output_tokens=1000))
    )
    harness.providers["b"].queue("extract", FakeReply(GOOD))
    budget = harness.budget()
    outcome = await harness.run(budget)
    assert outcome.failure is not None
    assert outcome.failure.reason == "budget"
    assert harness.providers["b"].requests == []
    assert budget.spent == Decimal("0.010010")
    assert outcome.cost == Decimal("0.010010")


async def test_an_open_breaker_skips_the_entry() -> None:
    harness = Harness(["a", "b"])
    from docextract import clock

    await harness.store.save(
        Health("a", "m-a", State.OPEN, open_until=clock.utcnow().replace(year=2100), updated_at=clock.utcnow())
    )
    harness.providers["b"].queue("extract", FakeReply(GOOD))
    outcome = await harness.run()
    assert outcome.success is not None
    assert outcome.success.provider == "b"
    assert [(c.provider, c.status, c.error_class) for c in outcome.calls] == [
        ("a", "skipped", "circuit_open"),
        ("b", "ok", None),
    ]
    assert harness.providers["a"].requests == []


async def test_repeated_failures_open_the_breaker_for_later_documents() -> None:
    harness = Harness(["a", "b"])
    for _ in range(2):  # 2 documents x 3 attempts = 6 consecutive failures
        harness.providers["a"].queue("extract", *(ProviderServerError("500") for _ in range(3)))
        harness.providers["b"].queue("extract", FakeReply(GOOD))
        await harness.run()
    assert harness.router.breakers.get("a", "m-a").state == State.OPEN
    harness.providers["b"].queue("extract", FakeReply(GOOD))
    before = len(harness.providers["a"].requests)
    outcome = await harness.run()
    assert len(harness.providers["a"].requests) == before  # skipped while open
    assert outcome.calls[0].error_class == "circuit_open"


async def test_an_empty_route_fails_as_empty() -> None:
    harness = Harness(["a"])
    outcome = await harness.router.run("escalate", REQUEST, accept, harness.budget())
    assert outcome.failure is not None
    assert outcome.failure.reason == "empty"
