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
from docextract.llm.breakers import BreakerBoard, Permit, State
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


@dataclass(frozen=True)
class RouteSuccess:
    data: dict[str, Any]
    provider: str
    model: str
    fallback_depth: int
    strict: bool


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
    ) -> None:
        self.config = config
        self.providers = providers
        self.breakers = breakers
        self._sleep = sleep
        self._rng = rng

    def has_route(self, purpose: Purpose) -> bool:
        return bool(self.config.route(purpose))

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
            )
        )
        metrics.LLM_CALLS.labels(purpose, entry.provider, entry.model, status, error_class or "").inc()
        if status != "skipped":
            metrics.LLM_LATENCY.labels(entry.provider, entry.model).observe(latency_ms / 1000)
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
        entries = self.config.route(purpose)[: self.config.policy.max_fallback_depth + 1]
        if not entries:
            outcome.failure = RouteFailure("empty", f"no provider is configured for the {purpose} route")
            return outcome
        unavailable: list[str] = []
        deterministic: list[str] = []
        for depth, entry in enumerate(entries):
            if budget.exhausted:
                outcome.failure = RouteFailure("budget", f"per-document cost cap reached ({budget.spent} USD)")
                return outcome
            provider = self.providers[entry.provider]
            breaker = self.breakers.get(entry.provider, entry.model)
            permit = await breaker.acquire()
            metrics.breaker_state(entry.provider, entry.model, breaker.state.value)
            if permit is None:
                self._record(
                    outcome, purpose, entry, attempt=0, depth=depth, status="skipped", error_class="circuit_open"
                )
                unavailable.append(f"{entry.label}: circuit open")
                continue
            success, problem = await self._run_entry(
                outcome, purpose, request, entry, depth, provider, permit, accept, budget
            )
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
    ) -> tuple[RouteSuccess | None, tuple[str, str] | None]:
        """One route entry: retries, repair. Returns (success, None) or (None, (kind, detail))."""
        breaker = self.breakers.get(entry.provider, entry.model)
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
                )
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
                if isinstance(exc, ProviderAuthError):
                    # Ops alert: a key is wrong, revoked or lacks access (§10.4).
                    log.error("llm_auth_error", provider=entry.provider, model=entry.model, error=exc.message[:500])
                if exc.retryable and retries < len(RETRY_DELAYS_S) and breaker.state == State.CLOSED:
                    await self._sleep(self._delay(retries))
                    retries += 1
                    continue
                return None, ("unavailable" if exc.unavailable else "deterministic", exc.error_class)
            latency = result.latency_ms or int((asyncio.get_running_loop().time() - started) * 1000)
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
            )
            return RouteSuccess(data, entry.provider, entry.model, depth, result.strict), None
