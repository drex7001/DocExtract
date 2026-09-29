"""Circuit breakers (§10.5): open / half-open / closed, the doubling re-open period, and convergence of
several workers through the `provider_health` table."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from docextract.db.engine import Database
from docextract.llm.breakers import (
    SYNC_INTERVAL_S,
    Breaker,
    Health,
    MemoryBreakerStore,
    Permit,
    PostgresBreakerStore,
    State,
    open_duration,
)

from .authutil import FrozenClock, freeze_clock


class Ticker:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _breaker(store: object, ticker: Ticker, provider: str = "p", model: str = "m") -> Breaker:
    return Breaker(provider, model, store, monotonic=ticker)  # type: ignore[arg-type]


async def _fail(breaker: Breaker, times: int, error_class: str = "server_error") -> None:
    for _ in range(times):
        permit = await breaker.acquire()
        assert permit is not None
        await breaker.record(permit, ok=False, error_class=error_class)


def test_open_durations_double_up_to_ten_minutes() -> None:
    assert [int(open_duration(n).total_seconds()) for n in range(6)] == [60, 120, 240, 480, 600, 600]


async def test_five_consecutive_failures_open_then_one_probe_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = freeze_clock(monkeypatch)
    breaker = _breaker(MemoryBreakerStore(), Ticker())
    await _fail(breaker, 4)
    assert breaker.state == State.CLOSED
    await _fail(breaker, 1)
    assert breaker.state == State.OPEN
    assert breaker.health.open_until == clock.now + timedelta(seconds=60)
    assert breaker.health.last_error_class == "server_error"
    assert await breaker.acquire() is None
    clock.advance(seconds=61)
    probe = await breaker.acquire()
    assert probe == Permit(probe=True)
    assert breaker.state == State.HALF_OPEN
    assert await breaker.acquire() is None  # one probe at a time
    await breaker.record(probe, ok=True)
    assert breaker.state == State.CLOSED
    assert breaker.health.open_count == 0
    assert await breaker.acquire() == Permit()


async def test_a_failed_probe_reopens_for_twice_as_long(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = freeze_clock(monkeypatch)
    breaker = _breaker(MemoryBreakerStore(), Ticker())
    await _fail(breaker, 5)
    for expected in (120, 240, 480, 600, 600):
        clock.advance(seconds=601)
        probe = await breaker.acquire()
        assert probe is not None
        assert probe.probe
        await breaker.record(probe, ok=False, error_class="timeout")
        assert breaker.state == State.OPEN
        assert breaker.health.open_until == clock.now + timedelta(seconds=expected)


async def test_error_rate_over_the_window_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze_clock(monkeypatch)
    ticker = Ticker()
    breaker = _breaker(MemoryBreakerStore(), ticker)
    for index in range(9):  # alternating: never 5 in a row, 50 % errors but fewer than 10 calls
        permit = await breaker.acquire()
        assert permit is not None
        await breaker.record(permit, ok=index % 2 == 0)
        ticker.now += 1
    assert breaker.state == State.CLOSED
    permit = await breaker.acquire()
    assert permit is not None
    await breaker.record(permit, ok=False)  # 10 calls, 5 errors: 50 %
    assert breaker.state == State.OPEN


async def test_calls_older_than_the_window_do_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze_clock(monkeypatch)
    ticker = Ticker()
    breaker = _breaker(MemoryBreakerStore(), ticker)
    for index in range(9):
        permit = await breaker.acquire()
        assert permit is not None
        await breaker.record(permit, ok=index % 2 == 0)
    ticker.now += 61  # the window's calls expire
    permit = await breaker.acquire()
    assert permit is not None
    await breaker.record(permit, ok=False)
    assert breaker.state == State.CLOSED


async def test_a_success_resets_the_consecutive_count(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze_clock(monkeypatch)
    breaker = _breaker(MemoryBreakerStore(), Ticker())
    await _fail(breaker, 4)
    permit = await breaker.acquire()
    assert permit is not None
    await breaker.record(permit, ok=True)
    await _fail(breaker, 4)
    assert breaker.state == State.CLOSED


class BrokenStore:
    async def load(self, provider: str, model: str) -> Health | None:
        raise ConnectionError("database down")

    async def save(self, health: Health) -> None:
        raise ConnectionError("database down")

    async def claim_probe(self, provider: str, model: str, now: object) -> bool:
        raise ConnectionError("database down")


async def test_breakers_keep_working_without_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = freeze_clock(monkeypatch)
    breaker = _breaker(BrokenStore(), Ticker())
    await _fail(breaker, 5)
    assert breaker.state == State.OPEN
    clock.advance(seconds=61)
    probe = await breaker.acquire()
    assert probe is not None
    assert probe.probe
    await breaker.record(probe, ok=True)
    assert breaker.state == State.CLOSED


async def test_workers_converge_through_provider_health(app_db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    clock: FrozenClock = freeze_clock(monkeypatch)
    store = PostgresBreakerStore(app_db)
    provider = f"p-{uuid.uuid4().hex[:8]}"
    ticker_a, ticker_b = Ticker(), Ticker()
    worker_a = _breaker(store, ticker_a, provider)
    worker_b = _breaker(store, ticker_b, provider)
    assert await worker_b.acquire() == Permit()  # B has synced once: nothing stored yet

    await _fail(worker_a, 5)  # A opens and writes the row immediately
    row = await store.load(provider, "m")
    assert row is not None
    assert row.state == State.OPEN
    assert await worker_b.acquire() == Permit()  # B hasn't looked again yet (≤ 1 read per 5 s)
    ticker_b.now += SYNC_INTERVAL_S + 1
    assert await worker_b.acquire() is None  # B adopts the open state
    assert worker_b.state == State.OPEN

    clock.advance(seconds=61)
    probe_b = await worker_b.acquire()
    probe_a = await worker_a.acquire()
    assert probe_b is not None
    assert probe_b.probe
    assert probe_a is None  # the probe claim is exclusive across workers

    await worker_b.record(probe_b, ok=True)
    ticker_a.now += SYNC_INTERVAL_S + 1
    assert await worker_a.acquire() == Permit()  # A adopts the close
    assert worker_a.state == State.CLOSED
    row = await store.load(provider, "m")
    assert row is not None
    assert (row.state, row.open_count, row.open_until) == (State.CLOSED, 0, None)


async def test_a_lost_probe_can_be_reclaimed(app_db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = freeze_clock(monkeypatch)
    store = PostgresBreakerStore(app_db)
    provider = f"p-{uuid.uuid4().hex[:8]}"
    await store.save(Health(provider, "m", State.OPEN, open_until=clock.now, updated_at=clock.now))
    assert await store.claim_probe(provider, "m", clock.now)
    assert not await store.claim_probe(provider, "m", clock.now + timedelta(seconds=30))
    # The prober died without reporting: after the probe timeout another worker may try.
    assert await store.claim_probe(provider, "m", clock.now + timedelta(seconds=121))
    assert not await store.claim_probe(f"{provider}-unknown", "m", clock.now)
