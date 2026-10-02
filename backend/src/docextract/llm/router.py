"""The LLM router: fallback chain, in-provider retries, breakers, repair, budget (ARCHITECTURE.md §10.4).

`Router.run(purpose, request, accept, budget)` walks the route's entries (at most
`max_fallback_depth + 1`) until one produces output that `accept` takes:

- a transient error (timeout, connection, 5xx, 429) is retried in the same provider twice, after
  ~1 s and ~3 s with jitter; any other error falls back immediately (auth errors also log an alert);
- an open breaker skips the entry; a half-open breaker lets exactly one probe through;
- output that is not JSON, or that `accept` rejects (it doesn't fit the template), gets one repair
  attempt in the same provider with the problems stated, then falls back;
- before every call the per-document budget is checked; once it's spent nothing more is called.

Escalation (quality) is not the router's business: the pipeline calls the `escalate` route itself.
Every attempt, and every skipped entry, is returned as a `CallRecord` (→ `llm_calls`).

An organization's own keys (M10): `router.for_org(keys)` routes through every declared entry of a provider the
organization has a key for, with its key (`byo` calls), plus — unless `keys_only` — the platform's entries. BYO calls
are the organization's business: they never trip or consult the shared circuit breakers (a customer's revoked key must
not open the breaker for everyone), only the operator's kill-switch stops them.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from docextract import clock, jsonutil
from docextract.llm.base import (
    ExtractionProvider,
    ExtractionRequest,
    ProviderAuthError,
    ProviderError,
    ProviderResult,
    ProviderTimeoutError,
    Purpose,
    SchemaInvalidOutputError,
    Usage,
)
from docextract.llm.breakers import Breaker, BreakerBoard, Permit, State
from docextract.llm.config import LLMConfig, RouteEntry
from docextract.llm.pricing import call_cost
from docextract.logs import get_logger
from docextract.observability import metrics
from docextract.observability.tracing import tracer

log = get_logger("docextract.llm.router")

RETRY_DELAYS_S = (1.0, 3.0)
JITTER = 0.25
MAX_REPAIR_ECHO = 4000  # characters of the rejected output quoted back in the repair prompt

CallStatus = Literal["ok", "error", "skipped"]
FailureReason = Literal["unavailable", "deterministic", "budget", "empty"]


class OutputRejectedError(ValueError):
    """Raised by an `accept` callback: the parsed output doesn't fit what was asked for."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


Accept = Callable[[Any], dict[str, Any]]


@dataclass(frozen=True)
class CallRecord:
    purpose: Purpose
    provider: str
    model: str
    attempt: int  # 1-based within the entry: retries and the repair count up
    fallback_depth: int
    status: CallStatus
    error_class: str | None
    usage: Usage
    latency_ms: int
    cost_usd: Decimal
    created_at: datetime
    byo: bool = False  # made with the organization's own key


@dataclass(frozen=True)
class OrgKeys:
    """An organization's own provider keys for one run: route-entry provider name → a provider built with its key."""

    providers: Mapping[str, ExtractionProvider]
    keys_only: bool = False


@dataclass(frozen=True)
class RouteSuccess:
    data: dict[str, Any]
    provider: str
    model: str
    fallback_depth: int
    strict: bool
    byo: bool = False


@dataclass(frozen=True)
class RouteFailure:
    reason: FailureReason
    detail: str


@dataclass
class Budget:
    """Per-document LLM spend (§12.5). `cap=None` means unlimited."""

    cap: Decimal | None
    spent: Decimal = Decimal(0)

    @property
    def exhausted(self) -> bool:
        return self.cap is not None and self.spent >= self.cap

    def add(self, cost: Decimal) -> None:
        self.spent += cost


@dataclass
class RouteOutcome:
    success: RouteSuccess | None = None
    failure: RouteFailure | None = None
    calls: list[CallRecord] = field(default_factory=list)

    @property
    def cost(self) -> Decimal:
        return sum((call.cost_usd for call in self.calls), Decimal(0))

    @property
    def byo_cost(self) -> Decimal:
        return sum((call.cost_usd for call in self.calls if call.byo), Decimal(0))


def repair_feedback(problems: list[str], output: str) -> str:
    echo = output if len(output) <= MAX_REPAIR_ECHO else output[:MAX_REPAIR_ECHO] + "…"
    listed = "\n".join(f"- {problem}" for problem in problems[:20])
    return (
        "Your previous answer could not be used because it does not match the required JSON schema:\n"
        f"{listed}\n\nPrevious answer:\n{echo}\n\n"
        "Answer again with a single JSON object that matches the schema exactly."
    )


class Router:
    def __init__(
        self,
        config: LLMConfig,
        providers: Mapping[str, ExtractionProvider],
        breakers: BreakerBoard,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: Callable[[], float] = random.random,
        org: OrgKeys | None = None,
    ) -> None:
        self.config = config
        self.providers = providers
        self.breakers = breakers
        self.org = org
        self._sleep = sleep
        self._rng = rng

    def for_org(self, org: OrgKeys | None) -> Router:
        """This router as one organization sees it: its own keys first-class, the platform's unless `keys_only`."""
        if org is None:
            return self
        return Router(self.config, self.providers, self.breakers, sleep=self._sleep, rng=self._rng, org=org)

    def entries(self, purpose: Purpose) -> list[tuple[RouteEntry, bool]]:
        """The route's entries in order, each with whether it runs on the organization's own key."""
        if self.org is None:
            return [(entry, False) for entry in self.config.route(purpose)]
        platform = set(self.config.route(purpose))
        found: list[tuple[RouteEntry, bool]] = []
        for entry in self.config.declared_route(purpose) or self.config.route(purpose):
            if entry.provider in self.org.providers:
                found.append((entry, True))
            elif not self.org.keys_only and entry in platform:
                found.append((entry, False))
        return found

    def has_route(self, purpose: Purpose) -> bool:
        return bool(self.entries(purpose))

    def _delay(self, retry: int) -> float:
        base = RETRY_DELAYS_S[retry]
        return base * (1 + JITTER * (2 * self._rng() - 1))

    def _entry_request(self, request: ExtractionRequest, entry: RouteEntry, purpose: Purpose) -> ExtractionRequest:
        policy = self.config.policy
        return replace(
            request,
            purpose=purpose,
            model=entry.model,
            reasoning=entry.reasoning,
            timeout_s=policy.timeout_s,
            max_output_tokens=entry.max_output_tokens or policy.max_output_tokens,
        )

    def _record(
        self,
        outcome: RouteOutcome,
        purpose: Purpose,
        entry: RouteEntry,
        *,
        attempt: int,
        depth: int,
        status: CallStatus,
        error_class: str | None = None,
        usage: Usage | None = None,
        latency_ms: int = 0,
        budget: Budget | None = None,
        byo: bool = False,
    ) -> None:
        usage = usage or Usage()
        cost = call_cost(self.config.pricing, entry.provider, entry.model, usage)
        if budget is not None:
            budget.add(cost)
        outcome.calls.append(
            CallRecord(
                purpose=purpose,
                provider=entry.provider,
                model=entry.model,
                attempt=attempt,
                fallback_depth=depth,
                status=status,
                error_class=error_class,
                usage=usage,
                latency_ms=latency_ms,
                cost_usd=cost,
                created_at=clock.utcnow(),
                byo=byo,
            )
        )
        metrics.LLM_CALLS.labels(purpose, entry.provider, entry.model, status, error_class or "").inc()
        if status != "skipped":
            metrics.LLM_LATENCY.labels(entry.provider, entry.model).observe(latency_ms / 1000)
            if not byo:  # platform spend only: the organization pays its own key's calls
                metrics.LLM_COST.labels(entry.provider, entry.model).inc(float(cost))
            for direction, count in (
                ("input", usage.input_tokens),
                ("cached_input", usage.cached_tokens),
                ("output", usage.output_tokens),
                ("reasoning", usage.reasoning_tokens),
            ):
                if count:
                    metrics.LLM_TOKENS.labels(entry.provider, entry.model, direction).inc(count)

    async def _call(self, provider: ExtractionProvider, request: ExtractionRequest) -> ProviderResult:
        with tracer.start_as_current_span(
            "llm.call",
            attributes={"llm.provider": provider.name, "llm.model": request.model, "llm.purpose": request.purpose},
        ):
            try:
                # Adapters pass the timeout to their SDK; this guard also covers a hung connection pool.
                async with asyncio.timeout(request.timeout_s + 10):
                    return await provider.extract(request)
            except TimeoutError:
                raise ProviderTimeoutError(f"no response within {request.timeout_s:.0f} s") from None

    async def run(self, purpose: Purpose, request: ExtractionRequest, accept: Accept, budget: Budget) -> RouteOutcome:
        outcome = RouteOutcome()
        entries = self.entries(purpose)[: self.config.policy.max_fallback_depth + 1]
        if not entries:
            detail = (
                f"none of the organization's own LLM keys covers the {purpose} route"
                if self.org is not None and self.org.keys_only
                else f"no provider is configured for the {purpose} route"
            )
            outcome.failure = RouteFailure("empty", detail)
            return outcome
        unavailable: list[str] = []
        deterministic: list[str] = []
        for depth, (entry, byo) in enumerate(entries):
            if budget.exhausted:
                outcome.failure = RouteFailure("budget", f"per-document cost cap reached ({budget.spent} USD)")
                return outcome
            breaker = self.breakers.get(entry.provider, entry.model)
            if byo:
                assert self.org is not None
                provider = self.org.providers[entry.provider]
                permit: Permit | None = None if await breaker.kill_switched() else Permit()
            else:
                provider = self.providers[entry.provider]
                permit = await breaker.acquire()
                metrics.breaker_state(entry.provider, entry.model, breaker.state.value)
            if permit is None:
                self._record(
                    outcome,
                    purpose,
                    entry,
                    attempt=0,
                    depth=depth,
                    status="skipped",
                    error_class="circuit_open",
                    byo=byo,
                )
                unavailable.append(f"{entry.label}: circuit open")
                continue
            success, problem = await self._run_entry(
                outcome, purpose, request, entry, depth, provider, permit, accept, budget, None if byo else breaker
            )
            if not byo:
                metrics.breaker_state(entry.provider, entry.model, breaker.state.value)
            if success is not None:
                outcome.success = success
                if depth > 0:
                    metrics.FALLBACKS.labels(purpose).inc()
                return outcome
            assert problem is not None
            kind, detail = problem
            if kind == "budget":
                outcome.failure = RouteFailure("budget", detail)
                return outcome
            (unavailable if kind == "unavailable" else deterministic).append(f"{entry.label}: {detail}")
        if unavailable:
            outcome.failure = RouteFailure("unavailable", "; ".join(unavailable + deterministic))
        else:
            outcome.failure = RouteFailure("deterministic", "; ".join(deterministic))
        return outcome

    async def _run_entry(
        self,
        outcome: RouteOutcome,
        purpose: Purpose,
        base: ExtractionRequest,
        entry: RouteEntry,
        depth: int,
        provider: ExtractionProvider,
        permit: Permit,
        accept: Accept,
        budget: Budget,
        breaker: Breaker | None,
    ) -> tuple[RouteSuccess | None, tuple[str, str] | None]:
        """One route entry: retries, repair. Returns (success, None) or (None, (kind, detail)). `breaker` is None
        for a call on the organization's own key (never recorded in the shared breakers)."""
        byo = breaker is None
        request = self._entry_request(base, entry, purpose)
        attempt = 0
        retries = 0
        repaired = False
        while True:
            if budget.exhausted:
                return None, ("budget", f"per-document cost cap reached ({budget.spent} USD)")
            attempt += 1
            started = asyncio.get_running_loop().time()
            try:
                result = await self._call(provider, request)
            except ProviderError as exc:
                latency = int((asyncio.get_running_loop().time() - started) * 1000)
                self._record(
                    outcome,
                    purpose,
                    entry,
                    attempt=attempt,
                    depth=depth,
                    status="error",
                    error_class=exc.error_class,
                    usage=exc.usage,
                    latency_ms=latency,
                    budget=budget,
                    byo=byo,
                )
                if breaker is not None:
                    await breaker.record(permit, ok=not exc.unavailable, error_class=exc.error_class)
                permit = Permit()
                log.warning(
                    "llm_call_failed",
                    purpose=purpose,
                    provider=entry.provider,
                    model=entry.model,
                    attempt=attempt,
                    error_class=exc.error_class,
                    status_code=exc.status_code,
                    error=exc.message[:500],
                )
                if isinstance(exc, ProviderAuthError) and not byo:
                    # Ops alert: a key is wrong, revoked or lacks access (§10.4). An organization's own key is theirs.
                    log.error("llm_auth_error", provider=entry.provider, model=entry.model, error=exc.message[:500])
                closed = breaker is None or breaker.state == State.CLOSED
                if exc.retryable and retries < len(RETRY_DELAYS_S) and closed:
                    await self._sleep(self._delay(retries))
                    retries += 1
                    continue
                return None, ("unavailable" if exc.unavailable else "deterministic", exc.error_class)
            latency = result.latency_ms or int((asyncio.get_running_loop().time() - started) * 1000)
            if breaker is not None:
                await breaker.record(permit, ok=True)
            permit = Permit()
            try:
                try:
                    parsed = jsonutil.loads(result.json_text)
                except ValueError as exc:
                    raise OutputRejectedError([f"not valid JSON: {exc}"]) from None
                data = accept(parsed)
            except OutputRejectedError as rejected:
                self._record(
                    outcome,
                    purpose,
                    entry,
                    attempt=attempt,
                    depth=depth,
                    status="error",
                    error_class=SchemaInvalidOutputError.error_class,
                    usage=result.usage,
                    latency_ms=latency,
                    budget=budget,
                    byo=byo,
                )
                log.warning(
                    "llm_output_rejected",
                    purpose=purpose,
                    provider=entry.provider,
                    model=entry.model,
                    strict=result.strict,
                    problems=rejected.problems[:5],
                )
                if repaired:
                    return None, ("deterministic", SchemaInvalidOutputError.error_class)
                repaired = True
                feedback = repair_feedback(rejected.problems, result.json_text)
                request = replace(request, feedback=f"{base.feedback}\n\n{feedback}" if base.feedback else feedback)
                continue
            self._record(
                outcome,
                purpose,
                entry,
                attempt=attempt,
                depth=depth,
                status="ok",
                usage=result.usage,
                latency_ms=latency,
                budget=budget,
                byo=byo,
            )
            return RouteSuccess(data, entry.provider, entry.model, depth, result.strict, byo), None
