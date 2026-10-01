"""Credits hook (ARCHITECTURE.md §14.4). An upload reserves its pages before the job is enqueued, in the
same transaction; the pipeline commits the actual page count when the extraction finishes, or releases
the reservation when it fails — in its persist transaction (M4). The credit ledger itself arrives in M8
(core `billing/`, D-018).

`NoopCredits` (`BILLING_PROVIDER=none`, every self-host): unlimited, nothing recorded beyond the
extraction's `billed_pages`, and usage is reported per calendar month UTC (D-014).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.config import Settings
from docextract.extractions.models import Extraction
from docextract.templates.models import TemplateTest


class InsufficientCreditsError(Exception):
    def __init__(self, pages_required: int, pages_remaining: int) -> None:
        super().__init__(f"{pages_required} pages required, {pages_remaining} remaining")
        self.pages_required = pages_required
        self.pages_remaining = pages_remaining


@dataclass(frozen=True)
class UsageSummary:
    period_start: datetime
    period_end: datetime
    pages_used: int
    pages_included: int | None  # None: unlimited
    credits_remaining: int | None  # None: unlimited
    unlimited: bool


class Credits(Protocol):
    async def reserve(self, session: AsyncSession, *, org_id: uuid.UUID, extraction_id: uuid.UUID, pages: int) -> None:
        """Reserve `pages` for the extraction inside the caller's transaction; raises
        InsufficientCreditsError when the balance can't cover them."""
        ...

    async def commit(self, session: AsyncSession, *, org_id: uuid.UUID, extraction_id: uuid.UUID, pages: int) -> None:
        """Charge `pages` for a finished extraction, settling its reservation."""
        ...

    async def release(self, session: AsyncSession, *, org_id: uuid.UUID, extraction_id: uuid.UUID) -> None:
        """Return a failed extraction's reservation (failures are never charged)."""
        ...

    async def usage(self, session: AsyncSession, *, org_id: uuid.UUID, now: datetime) -> UsageSummary: ...


def calendar_month(now: datetime) -> tuple[datetime, datetime]:
    start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return start, end


async def pages_used(session: AsyncSession, org_id: uuid.UUID, start: datetime, end: datetime) -> int:
    """Pages counted against the organization in [start, end): billed pages of its extractions and of its
    template test runs (D-035)."""
    extractions = (
        await session.execute(
            select(func.coalesce(func.sum(Extraction.billed_pages), 0)).where(
                Extraction.organization_id == org_id, Extraction.created_at >= start, Extraction.created_at < end
            )
        )
    ).scalar_one()
    tests = (
        await session.execute(
            select(func.coalesce(func.sum(TemplateTest.billed_pages), 0)).where(
                TemplateTest.organization_id == org_id, TemplateTest.created_at >= start, TemplateTest.created_at < end
            )
        )
    ).scalar_one()
    return int(extractions) + int(tests)


class NoopCredits:
    async def reserve(self, session: AsyncSession, *, org_id: uuid.UUID, extraction_id: uuid.UUID, pages: int) -> None:
        return None

    async def commit(self, session: AsyncSession, *, org_id: uuid.UUID, extraction_id: uuid.UUID, pages: int) -> None:
        return None

    async def release(self, session: AsyncSession, *, org_id: uuid.UUID, extraction_id: uuid.UUID) -> None:
        return None

    async def usage(self, session: AsyncSession, *, org_id: uuid.UUID, now: datetime) -> UsageSummary:
        start, end = calendar_month(now)
        used = await pages_used(session, org_id, start, end)
        return UsageSummary(start, end, used, pages_included=None, credits_remaining=None, unlimited=True)


def credits_for(settings: Settings) -> Credits:
    if settings.billing_provider == "none":
        return NoopCredits()
    raise ValueError(
        f"DOCEXTRACT_BILLING_PROVIDER={settings.billing_provider} is not available in this version "
        "(the credit ledger arrives with billing, M8); use `none`"
    )
