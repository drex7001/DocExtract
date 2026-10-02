"""Circuit breakers per (provider, model) (ARCHITECTURE.md §10.5).

Each worker process keeps a `Breaker` per key and counts its own calls; state *transitions* are shared
through the `provider_health` table so all workers converge:

- **closed → open** on 5 consecutive failures, or an error rate ≥ 50 % over the last 20 calls within
  60 s (once at least 10 calls are in that window, so two early failures can't open it);
- **open** 60 s: calls skip to the next route entry;
- **half-open**: exactly one probe call across all workers (claimed with a conditional UPDATE);
  success → closed, failure → open again for 120 s, doubling up to 10 minutes.

An operator can also force a breaker open from the console (the kill-switch, M9): `provider_health.forced_open`
keeps it open, whatever the calls say, until the operator closes it again; workers see it within 5 s.

Opening and closing are written immediately; other workers read the row at most every 5 s. Only
"unavailable" errors (timeouts, 5xx, connection, 429, auth) count as failures — a refusal or an
invalid output means the provider is up. If the database can't be reached, breakers keep working
from local state.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from sqlalchemy import text

from docextract import clock
from docextract.db.engine import Database
from docextract.logs import get_logger

log = get_logger("docextract.llm.breakers")

CONSECUTIVE_FAILURES = 5
WINDOW_CALLS = 20
WINDOW_SECONDS = 60.0
MIN_WINDOW_CALLS = 10
ERROR_RATE = 0.5
FIRST_OPEN = timedelta(seconds=60)
MAX_OPEN = timedelta(minutes=10)
SYNC_INTERVAL_S = 5.0
PROBE_TIMEOUT = timedelta(seconds=120)  # a claimed probe that never reported back


class State(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class Health:
    """One `provider_health` row: the shared part of a breaker's state."""

    provider: str
    model: str
    state: State = State.CLOSED
    open_count: int = 0  # consecutive openings without a successful probe (doubling)
    open_until: datetime | None = None
    probe_started_at: datetime | None = None
    last_error_class: str | None = None
    updated_at: datetime | None = None
    forced_open: bool = False  # the operator's kill-switch; never written by the breakers themselves


def open_duration(open_count: int) -> timedelta:
    """60 s the first time, then 120 s, 240 s, … up to 10 minutes."""
    duration: timedelta = min(FIRST_OPEN * (2**open_count), MAX_OPEN)
    return duration


class BreakerStore(Protocol):
    async def load(self, provider: str, model: str) -> Health | None: ...

    async def save(self, health: Health) -> None: ...

    async def claim_probe(self, provider: str, model: str, now: datetime) -> bool:
        """Atomically become the one half-open probe, if the breaker's open period is over."""
        ...


class MemoryBreakerStore:
    """Process-local store: `docextract eval`, tests, and a fallback when there is no database."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], Health] = {}

    async def load(self, provider: str, model: str) -> Health | None:
        return self.rows.get((provider, model))

    async def save(self, health: Health) -> None:
        self.rows[(health.provider, health.model)] = health

    async def claim_probe(self, provider: str, model: str, now: datetime) -> bool:
        row = self.rows.get((provider, model))
        if row is None or not _probe_claimable(row, now):
            return False
        self.rows[(provider, model)] = replace(row, state=State.HALF_OPEN, probe_started_at=now, updated_at=now)
        return True


def _probe_claimable(row: Health, now: datetime) -> bool:
    if row.state == State.CLOSED or (row.open_until is not None and row.open_until > now):
        return False
    return row.probe_started_at is None or row.probe_started_at < now - PROBE_TIMEOUT


_UPSERT = text(
    """
    INSERT INTO provider_health
        (provider, model, state, open_count, open_until, probe_started_at, last_error_class, updated_at)
    VALUES (:provider, :model, :state, :open_count, :open_until, :probe_started_at, :last_error_class, :updated_at)
    ON CONFLICT (provider, model) DO UPDATE SET
        state = EXCLUDED.state, open_count = EXCLUDED.open_count, open_until = EXCLUDED.open_until,
        probe_started_at = EXCLUDED.probe_started_at, last_error_class = EXCLUDED.last_error_class,
        updated_at = EXCLUDED.updated_at
    """
)
_SELECT = text(
    "SELECT provider, model, state, open_count, open_until, probe_started_at, last_error_class, updated_at, "
    "forced_open FROM provider_health WHERE provider = :provider AND model = :model"
)
_CLAIM = text(
    """
    UPDATE provider_health SET state = 'half_open', probe_started_at = :now, updated_at = :now
    WHERE provider = :provider AND model = :model AND state <> 'closed'
      AND (open_until IS NULL OR open_until <= :now)
      AND (probe_started_at IS NULL OR probe_started_at < :stale)
    RETURNING 1
    """
)


class PostgresBreakerStore:
    """`provider_health` (not tenant data: no RLS), through the app-role engine."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def load(self, provider: str, model: str) -> Health | None:
        async with self.db.engine.connect() as connection:
            row = (await connection.execute(_SELECT, {"provider": provider, "model": model})).mappings().first()
        if row is None:
            return None
        return Health(**{**row, "state": State(row["state"])})

    async def save(self, health: Health) -> None:
        async with self.db.engine.begin() as connection:
            await connection.execute(
                _UPSERT,
                {
                    "provider": health.provider,
                    "model": health.model,
                    "state": health.state.value,
                    "open_count": health.open_count,
                    "open_until": health.open_until,
                    "probe_started_at": health.probe_started_at,
                    "last_error_class": health.last_error_class,
                    "updated_at": health.updated_at,
                },
            )

    async def claim_probe(self, provider: str, model: str, now: datetime) -> bool:
        async with self.db.engine.begin() as connection:
            claimed = await connection.execute(
                _CLAIM, {"provider": provider, "model": model, "now": now, "stale": now - PROBE_TIMEOUT}
            )
            return claimed.first() is not None


@dataclass(frozen=True)
class Permit:
    probe: bool = False


@dataclass
class Breaker:
    provider: str
    model: str
    store: BreakerStore
    monotonic: Callable[[], float] = time.monotonic
    health: Health = field(init=False)
    consecutive_failures: int = 0
    window: deque[tuple[float, bool]] = field(default_factory=lambda: deque(maxlen=WINDOW_CALLS))
    probing: bool = False
    last_sync: float | None = None

    def __post_init__(self) -> None:
        self.health = Health(self.provider, self.model)

    @property
    def state(self) -> State:
        return self.health.state

    async def _sync(self) -> None:
        now = self.monotonic()
        if self.last_sync is not None and now - self.last_sync < SYNC_INTERVAL_S:
            return
        self.last_sync = now
        try:
            remote = await self.store.load(self.provider, self.model)
        except Exception as exc:  # the database is down: keep going on local state
            log.warning("breaker_sync_failed", provider=self.provider, model=self.model, error=str(exc))
            return
        if remote is None or remote.updated_at is None:
            return
        if remote.forced_open != self.health.forced_open:
            self.health = replace(self.health, forced_open=remote.forced_open)
        if self.health.updated_at is None or remote.updated_at > self.health.updated_at:
            if remote.state == State.CLOSED and self.health.state != State.CLOSED:
                self._reset_counts()
            self.health = remote

    async def _save(self) -> None:
        try:
            await self.store.save(self.health)
        except Exception as exc:
            log.warning("breaker_save_failed", provider=self.provider, model=self.model, error=str(exc))

    def _reset_counts(self) -> None:
        self.consecutive_failures = 0
        self.window.clear()

    async def kill_switched(self) -> bool:
        """Whether an operator forced this provider/model off (calls on organizations' own keys honour only this)."""
        await self._sync()
        return self.health.forced_open

    async def acquire(self) -> Permit | None:
        """A permit to call, or None when the breaker is open (skip to the next route entry)."""
        await self._sync()
        if self.health.forced_open:
            return None
        if self.health.state == State.CLOSED:
            return Permit()
        now = clock.utcnow()
        if self.probing or (self.health.open_until is not None and self.health.open_until > now):
            return None
        try:
            claimed = await self.store.claim_probe(self.provider, self.model, now)
        except Exception as exc:
            log.warning("breaker_claim_failed", provider=self.provider, model=self.model, error=str(exc))
            claimed = True  # no shared state: this process decides alone
        if not claimed:
            return None
        self.probing = True
        self.health = replace(self.health, state=State.HALF_OPEN, probe_started_at=now, updated_at=now)
        return Permit(probe=True)

    async def record(self, permit: Permit, *, ok: bool, error_class: str | None = None) -> None:
        now = clock.utcnow()
        if permit.probe:
            self.probing = False
            if ok:
                self._reset_counts()
                self.health = replace(
                    self.health,
                    state=State.CLOSED,
                    open_count=0,
                    open_until=None,
                    probe_started_at=None,
                    updated_at=now,
                )
                log.info("breaker_closed", provider=self.provider, model=self.model)
            else:
                self._open(now, self.health.open_count + 1, error_class)
            await self._save()
            return
        if self.health.state != State.CLOSED:
            return  # a call that started before another one opened the breaker
        tick = self.monotonic()
        self.window.append((tick, ok))
        if ok:
            self.consecutive_failures = 0
            return
        self.consecutive_failures += 1
        recent = [passed for at, passed in self.window if at > tick - WINDOW_SECONDS]
        failure_rate = recent.count(False) / len(recent)
        if self.consecutive_failures >= CONSECUTIVE_FAILURES or (
            len(recent) >= MIN_WINDOW_CALLS and failure_rate >= ERROR_RATE
        ):
            self._open(now, 0, error_class)
            await self._save()

    def _open(self, now: datetime, open_count: int, error_class: str | None) -> None:
        duration = open_duration(open_count)
        self._reset_counts()
        self.health = replace(
            self.health,
            state=State.OPEN,
            open_count=open_count,
            open_until=now + duration,
            probe_started_at=None,
            last_error_class=error_class,
            updated_at=now,
        )
        log.warning(
            "breaker_opened",
            provider=self.provider,
            model=self.model,
            seconds=int(duration.total_seconds()),
            error_class=error_class,
        )


class BreakerBoard:
    """All breakers of one process."""

    def __init__(self, store: BreakerStore) -> None:
        self.store = store
        self._breakers: dict[tuple[str, str], Breaker] = {}

    def get(self, provider: str, model: str) -> Breaker:
        key = (provider, model)
        if key not in self._breakers:
            self._breakers[key] = Breaker(provider, model, self.store)
        return self._breakers[key]

    def states(self) -> dict[tuple[str, str], State]:
        return {key: breaker.state for key, breaker in self._breakers.items()}
