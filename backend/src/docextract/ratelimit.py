"""Rate limiting (ARCHITECTURE.md §17, Appendix A.3). Fixed-window counters in PostgreSQL by default.

M2 uses it for login throttling and the per-IP limit on unauthenticated auth routes; M3 applies it to
`/v1` (per org, per endpoint, `RateLimit-*` headers) and adds the optional Valkey backend.
Counters hold no tenant data (keys are hashed identifiers), so the table has no RLS.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import String, delete, text
from sqlalchemy.orm import Mapped, mapped_column

from docextract import clock
from docextract.db.base import Base
from docextract.db.engine import Database


class RateLimitBucket(Base):
    __tablename__ = "rate_limits"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    window_start: Mapped[datetime]
    count: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(index=True)


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    reset_after_s: int  # seconds until the current window ends


class RateLimiter(Protocol):
    async def hit(self, key: str, *, limit: int, window_s: int, cost: int = 1) -> RateLimitResult:
        """Count `cost` against the key; `allowed` is False once the window's count exceeds `limit`."""
        ...

    async def peek(self, key: str, *, limit: int, window_s: int) -> RateLimitResult:
        """The key's state without counting."""
        ...

    async def reset(self, key: str) -> None: ...


def hashed_key(namespace: str, identifier: str) -> str:
    """Stable key that doesn't store the identifier (e.g. an email address) in clear text."""
    digest = hashlib.sha256(identifier.strip().lower().encode()).hexdigest()[:32]
    return f"{namespace}:{digest}"


def _window(now: datetime, window_s: int) -> tuple[datetime, int]:
    epoch = int(now.timestamp())
    start = epoch - epoch % window_s
    return datetime.fromtimestamp(start, now.tzinfo), start + window_s - epoch


_HIT_SQL = text(
    """
    INSERT INTO rate_limits (key, window_start, count, expires_at)
    VALUES (:key, :window_start, :cost, :expires_at)
    ON CONFLICT (key) DO UPDATE SET
        count = CASE WHEN rate_limits.window_start = EXCLUDED.window_start
                     THEN rate_limits.count + EXCLUDED.count ELSE EXCLUDED.count END,
        window_start = EXCLUDED.window_start,
        expires_at = EXCLUDED.expires_at
    RETURNING count
    """
)


class PostgresRateLimiter:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def hit(self, key: str, *, limit: int, window_s: int, cost: int = 1) -> RateLimitResult:
        now = clock.utcnow()
        window_start, reset_after = _window(now, window_s)
        async with self._db.sessionmaker() as session, session.begin():
            count: int = (
                await session.execute(
                    _HIT_SQL,
                    {
                        "key": key,
                        "window_start": window_start,
                        "cost": cost,
                        "expires_at": window_start + timedelta(seconds=window_s),
                    },
                )
            ).scalar_one()
        return RateLimitResult(count <= limit, limit, max(limit - count, 0), reset_after)

    async def peek(self, key: str, *, limit: int, window_s: int) -> RateLimitResult:
        now = clock.utcnow()
        window_start, reset_after = _window(now, window_s)
        async with self._db.sessionmaker() as session:
            count: int = (
                await session.execute(
                    text("SELECT count FROM rate_limits WHERE key = :key AND window_start = :window_start"),
                    {"key": key, "window_start": window_start},
                )
            ).scalar_one_or_none() or 0
        return RateLimitResult(count < limit, limit, max(limit - count, 0), reset_after)

    async def reset(self, key: str) -> None:
        async with self._db.sessionmaker() as session, session.begin():
            await session.execute(delete(RateLimitBucket).where(RateLimitBucket.key == key))


async def purge_expired(db: Database) -> int:
    async with db.sessionmaker() as session, session.begin():
        result = await session.execute(delete(RateLimitBucket).where(RateLimitBucket.expires_at < clock.utcnow()))
    return int(result.rowcount)  # type: ignore[attr-defined]
