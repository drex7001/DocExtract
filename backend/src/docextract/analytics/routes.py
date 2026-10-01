"""The dashboard overview (`/api/internal/org/overview`, `analytics:read`; §15.1): this period's documents
and pages against what the plan includes, auto-completion and failure counts, the 30-day trend, and the
review queue, and processing-time percentiles. Read from the `usage_daily` and `processing_times_daily` rollups
and the credits hook — never by scanning extractions, except the two indexed counts of what is waiting now.
The quality and usage pages are in `insights.py`."""

from __future__ import annotations

import datetime as dt
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import Select, func, select

from docextract import clock
from docextract.analytics.models import ProcessingTimeDaily, UsageDaily
from docextract.analytics.rollups import DURATION_BUCKETS_S
from docextract.auth.deps import OrgContext, require_permission
from docextract.auth.permissions import Permission
from docextract.billing.credits import Credits
from docextract.extractions.models import Extraction

router = APIRouter(prefix="/org/overview", tags=["analytics"])

Reader = Annotated[OrgContext, Depends(require_permission(Permission.ANALYTICS_READ))]
TREND_DAYS = 30


class Counts(BaseModel):
    documents: int = Field(description="Processing runs finished (a re-run counts again).")
    pages: int
    auto_completed: int = Field(description="Completed without human review.")
    needs_review: int
    failed: int


class DailyCounts(Counts):
    date: dt.date


class PeriodUsage(Counts):
    start: dt.datetime
    end: dt.datetime
    pages_used: int = Field(description="Pages billed in the period.")
    pages_included: int | None = Field(description="null: unlimited.")
    credits_remaining: int | None = Field(description="null: unlimited.")
    unlimited: bool


class ProcessingTime(BaseModel):
    """Upload (or re-run) to finished, over the period. Percentiles are the upper bound of a histogram bucket
    (2, 4, … 60, 90, 120 … 3,600 s); null with `runs` > 0 means slower than an hour."""

    runs: int
    p50_s: int | None
    p95_s: int | None


def percentile_bound(counts: dict[int, int], share: float) -> int | None:
    """The upper bound (seconds) of the bucket that holds the `share` quantile; None past the last bound."""
    total = sum(counts.values())
    if total == 0:
        return None
    seen = 0
    for bucket in sorted(counts):
        seen += counts[bucket]
        if seen >= share * total:
            return DURATION_BUCKETS_S[bucket] if bucket < len(DURATION_BUCKETS_S) else None
    return None


class Overview(BaseModel):
    period: PeriodUsage
    processing_time: ProcessingTime
    trend: list[DailyCounts] = Field(description="The last 30 days (UTC), oldest first, zero-filled.")
    review_queue: int = Field(description="Documents waiting for review now.")
    in_progress: int = Field(description="Documents queued or processing now.")


def _sums(start: dt.date, end: dt.date) -> Select[int, int, int, int, int]:
    return select(
        func.coalesce(func.sum(UsageDaily.documents), 0),
        func.coalesce(func.sum(UsageDaily.pages), 0),
        func.coalesce(func.sum(UsageDaily.auto_completed), 0),
        func.coalesce(func.sum(UsageDaily.needs_review), 0),
        func.coalesce(func.sum(UsageDaily.failed), 0),
    ).where(UsageDaily.date >= start, UsageDaily.date < end)


@router.get("", operation_id="getOverview")
async def get_overview(request: Request, org: Reader) -> Overview:
    credits: Credits = request.app.state.credits
    now = clock.utcnow()
    today = now.astimezone(dt.UTC).date()
    first = today - dt.timedelta(days=TREND_DAYS - 1)
    async with org.session() as session:
        usage = await credits.usage(session, org_id=org.org_id, now=now)
        period = (
            await session.execute(
                _sums(usage.period_start.astimezone(dt.UTC).date(), usage.period_end.astimezone(dt.UTC).date())
            )
        ).one()
        rows = {
            row.date: row
            for row in (
                await session.execute(select(UsageDaily).where(UsageDaily.date >= first, UsageDaily.date <= today))
            ).scalars()
        }
        counts = await session.execute(
            select(Extraction.status, func.count())
            .where(Extraction.deleted_at.is_(None), Extraction.status.in_(("needs_review", "queued", "processing")))
            .group_by(Extraction.status)
        )
        waiting: dict[str, int] = dict(counts.all())
        histogram = {
            int(bucket): int(count)
            for bucket, count in (
                await session.execute(
                    select(ProcessingTimeDaily.bucket, func.sum(ProcessingTimeDaily.count))
                    .where(
                        ProcessingTimeDaily.date >= usage.period_start.astimezone(dt.UTC).date(),
                        ProcessingTimeDaily.date < usage.period_end.astimezone(dt.UTC).date(),
                    )
                    .group_by(ProcessingTimeDaily.bucket)
                )
            ).all()
        }
    trend = []
    for offset in range(TREND_DAYS):
        day = first + dt.timedelta(days=offset)
        row = rows.get(day)
        trend.append(
            DailyCounts(
                date=day,
                documents=row.documents if row else 0,
                pages=row.pages if row else 0,
                auto_completed=row.auto_completed if row else 0,
                needs_review=row.needs_review if row else 0,
                failed=row.failed if row else 0,
            )
        )
    documents, pages, auto_completed, needs_review, failed = (int(value) for value in period)
    return Overview(
        period=PeriodUsage(
            start=usage.period_start,
            end=usage.period_end,
            documents=documents,
            pages=pages,
            auto_completed=auto_completed,
            needs_review=needs_review,
            failed=failed,
            pages_used=usage.pages_used,
            pages_included=usage.pages_included,
            credits_remaining=usage.credits_remaining,
            unlimited=usage.unlimited,
        ),
        trend=trend,
        processing_time=ProcessingTime(
            runs=sum(histogram.values()),
            p50_s=percentile_bound(histogram, 0.5),
            p95_s=percentile_bound(histogram, 0.95),
        ),
        review_queue=waiting.get("needs_review", 0),
        in_progress=waiting.get("queued", 0) + waiting.get("processing", 0),
    )
