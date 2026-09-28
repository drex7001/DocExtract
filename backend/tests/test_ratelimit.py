from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from docextract import clock
from docextract.db.engine import Database
from docextract.ratelimit import PostgresRateLimiter, hashed_key, purge_expired


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    now = [datetime(2026, 9, 28, 12, 0, 5, tzinfo=UTC)]
    monkeypatch.setattr(clock, "utcnow", lambda: now[0])
    return now


async def test_fixed_window_counts_blocks_and_resets(app_db: Database, frozen: list[datetime]) -> None:
    limiter = PostgresRateLimiter(app_db)
    key = f"test:{uuid.uuid4().hex}"
    results = [await limiter.hit(key, limit=3, window_s=60) for _ in range(4)]
    assert [r.allowed for r in results] == [True, True, True, False]
    assert [r.remaining for r in results] == [2, 1, 0, 0]
    assert results[0].reset_after_s == 55

    peek = await limiter.peek(key, limit=3, window_s=60)
    assert not peek.allowed

    frozen[0] += timedelta(seconds=60)  # next window
    assert (await limiter.peek(key, limit=3, window_s=60)).allowed
    assert (await limiter.hit(key, limit=3, window_s=60)).remaining == 2

    await limiter.reset(key)
    assert (await limiter.peek(key, limit=3, window_s=60)).remaining == 3


async def test_purge_expired(app_db: Database, frozen: list[datetime]) -> None:
    limiter = PostgresRateLimiter(app_db)
    key = f"test:{uuid.uuid4().hex}"
    await limiter.hit(key, limit=3, window_s=60)
    frozen[0] += timedelta(minutes=5)
    assert await purge_expired(app_db) >= 1
    assert (await limiter.peek(key, limit=3, window_s=60)).remaining == 3


def test_hashed_key_hides_the_identifier() -> None:
    key = hashed_key("login-fail", " Alice@Example.com ")
    assert key == hashed_key("login-fail", "alice@example.com")
    assert "alice" not in key
