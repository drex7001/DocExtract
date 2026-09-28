"""Rate limiting (ARCHITECTURE.md §17, Appendix A.3). Fixed-window counters in PostgreSQL by default.

Used for login throttling, the per-IP limit on unauthenticated routes and the `/v1` per-organization
buckets (`docextract.api.limits`). `RATE_LIMIT_BACKEND=valkey` moves the counters to Valkey (redis-py,
D-026) for deployments with many API processes. Counters hold no tenant data (keys are hashed
identifiers or ids), so the table has no RLS.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

import redis.asyncio as redis_asyncio
from redis.exceptions import RedisError
from sqlalchemy import String, delete, text
from sqlalchemy.orm import Mapped, mapped_column

from docextract import clock
from docextract.config import Settings
from docextract.db.base import Base
from docextract.db.engine import Database
from docextract.logs import get_logger

log = get_logger("docextract.ratelimit")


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

    async def close(self) -> None: ...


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

    async def close(self) -> None:
        return None  # the database belongs to the app


class ValkeyRateLimiter:
    """Fixed-window counters in Valkey: one key per (identifier, window), INCRBY + EXPIRE in one
    MULTI. When Valkey is unreachable the limiter fails open and logs an error: rate limits protect
    capacity, and an optional cache must not take the API down with it."""

    def __init__(self, url: str) -> None:
        self._client: redis_asyncio.Redis = redis_asyncio.Redis.from_url(
            url, socket_timeout=2, socket_connect_timeout=2, health_check_interval=30
        )

    @staticmethod
    def _key(key: str, window_start: datetime) -> str:
        return f"dx:rl:{key}:{int(window_start.timestamp())}"

    async def hit(self, key: str, *, limit: int, window_s: int, cost: int = 1) -> RateLimitResult:
        window_start, reset_after = _window(clock.utcnow(), window_s)
        name = self._key(key, window_start)
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                pipe.incrby(name, cost)
                pipe.expire(name, window_s + 5)
                count, _ = await pipe.execute()
        except (RedisError, OSError) as exc:
            log.error("rate_limiter_unavailable", backend="valkey", error=str(exc))
            return RateLimitResult(True, limit, limit, reset_after)
        return RateLimitResult(int(count) <= limit, limit, max(limit - int(count), 0), reset_after)

    async def peek(self, key: str, *, limit: int, window_s: int) -> RateLimitResult:
        window_start, reset_after = _window(clock.utcnow(), window_s)
        try:
            raw = await self._client.get(self._key(key, window_start))
        except (RedisError, OSError) as exc:
            log.error("rate_limiter_unavailable", backend="valkey", error=str(exc))
            return RateLimitResult(True, limit, limit, reset_after)
        count = int(raw or 0)
        return RateLimitResult(count < limit, limit, max(limit - count, 0), reset_after)

    async def reset(self, key: str) -> None:
        # The window size isn't passed here, so clear every live window of the key.
        try:
            names = [name async for name in self._client.scan_iter(match=f"dx:rl:{key}:*", count=100)]
            if names:
                await self._client.delete(*names)
        except (RedisError, OSError) as exc:
            log.error("rate_limiter_unavailable", backend="valkey", error=str(exc))

    async def close(self) -> None:
        await self._client.aclose()


def rate_limiter_for(settings: Settings, db: Database) -> RateLimiter:
    if settings.rate_limit_backend == "valkey":
        assert settings.valkey_url is not None  # enforced by Settings validation
        return ValkeyRateLimiter(settings.valkey_url.get_secret_value())
    return PostgresRateLimiter(db)


async def purge_expired(db: Database) -> int:
    async with db.sessionmaker() as session, session.begin():
        result = await session.execute(delete(RateLimitBucket).where(RateLimitBucket.expires_at < clock.utcnow()))
    return int(result.rowcount)  # type: ignore[attr-defined]
