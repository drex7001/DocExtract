"""The one place "now" comes from, so tests can move time (session expiry, tokens, TOTP)."""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)
