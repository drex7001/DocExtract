"""The hourly rollup backfill (ARCHITECTURE.md §15.1: "updated incrementally in the persist transaction + hourly
backfill"). The pipeline writes every rollup in the transaction that finishes a run, so they are normally
complete; this fills the *days that have none* — documents finished before a rollup existed, or rows lost to a
restore — from the extractions themselves, over the last `LOOKBACK`. Existing rows are never changed (the
incremental counts are authoritative: they include runs a re-run has since replaced).

A SECURITY DEFINER function lists the (organization, day) gaps across tenants (migration 0009); each is filled in
the organization's own tenant transaction.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections import Counter, defaultdict
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.analytics.models import ProcessingTimeDaily, UsageBreakdownDaily, UsageDaily
from docextract.analytics.rollups import duration_bucket
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.extractions.models import Extraction
from docextract.llm.models import LlmCall
from docextract.logs import get_logger

log = get_logger("docextract.analytics")

LOOKBACK = dt.timedelta(days=35)  # the overview's 30-day trend, and a little more


async def _fill(
    session: AsyncSession, org_id: uuid.UUID, day: dt.date, *, usage: bool, breakdown: bool, times: bool
) -> None:
    start = dt.datetime.combine(day, dt.time(), tzinfo=dt.UTC)
    end = start + dt.timedelta(days=1)
    extractions = list(
        (
            await session.execute(
                select(Extraction).where(
                    Extraction.organization_id == org_id,
                    Extraction.completed_at >= start,
                    Extraction.completed_at < end,
                    Extraction.deleted_at.is_(None),
                    Extraction.status.not_in(("queued", "processing")),
                )
            )
        ).scalars()
    )
    if not extractions:
        return
    if usage:
        fallbacks = (
            await session.execute(
                select(func.count()).where(
                    LlmCall.extraction_id.in_([extraction.id for extraction in extractions]),
                    LlmCall.fallback_depth > 0,
                    LlmCall.created_at >= start,
                    LlmCall.created_at < end,
                )
            )
        ).scalar_one()
        byo_cost = (
            await session.execute(
                select(func.coalesce(func.sum(LlmCall.cost_usd), 0)).where(
                    LlmCall.extraction_id.in_([extraction.id for extraction in extractions]),
                    LlmCall.byo,
                    LlmCall.template_test_id.is_(None),
                )
            )
        ).scalar_one()
        reviewed = [
            e for e in extractions if e.status == "needs_review" or (e.status == "approved" and e.review_reasons)
        ]
        failed = [e for e in extractions if e.status == "failed"]
        await session.execute(
            insert(UsageDaily)
            .values(
                organization_id=org_id,
                date=day,
                documents=len(extractions),
                pages=sum(e.page_count or 0 for e in extractions),
                auto_completed=len(extractions) - len(reviewed) - len(failed),
                needs_review=len(reviewed),
                failed=len(failed),
                llm_cost_usd=sum((e.llm_cost_usd for e in extractions), Decimal(0)),
                byo_llm_cost_usd=Decimal(byo_cost),
                fallback_calls=int(fallbacks),
            )
            .on_conflict_do_nothing()
        )
    if breakdown:
        totals: dict[tuple[str, str], tuple[int, int, Decimal]] = defaultdict(lambda: (0, 0, Decimal(0)))
        for e in extractions:
            for dimension, key in (
                ("source", e.source),
                ("api_key", str(e.api_key_id) if e.api_key_id else ""),
                ("template", e.template_key[:64]),
            ):
                documents, pages, cost = totals[(dimension, key)]
                totals[(dimension, key)] = (documents + 1, pages + (e.page_count or 0), cost + e.llm_cost_usd)
        await session.execute(
            insert(UsageBreakdownDaily)
            .values(
                [
                    {
                        "organization_id": org_id,
                        "date": day,
                        "dimension": dimension,
                        "key": key,
                        "documents": documents,
                        "pages": pages,
                        "llm_cost_usd": cost,
                    }
                    for (dimension, key), (documents, pages, cost) in totals.items()
                ]
            )
            .on_conflict_do_nothing()
        )
    if times:
        buckets = Counter(
            duration_bucket((e.completed_at - e.queued_at).total_seconds())
            for e in extractions
            if e.completed_at is not None and e.queued_at is not None
        )
        if buckets:
            await session.execute(
                insert(ProcessingTimeDaily)
                .values(
                    [
                        {"organization_id": org_id, "date": day, "bucket": bucket, "count": count}
                        for bucket, count in buckets.items()
                    ]
                )
                .on_conflict_do_nothing()
            )


async def backfill(db: Database, now: dt.datetime) -> int:
    """Fill missing rollup days of the last `LOOKBACK`; returns how many (organization, day) were filled."""
    async with db.sessionmaker() as session:
        gaps = (
            await session.execute(
                text("SELECT organization_id, day, usage, breakdown, times FROM rollup_gaps(:since)"),
                {"since": (now - LOOKBACK).date()},
            )
        ).all()
    filled = 0
    for org_id, day, usage, breakdown, times in gaps:
        if not (usage or breakdown or times):
            continue
        async with tenant_session(db, org_id) as session:
            await _fill(session, org_id, day, usage=usage, breakdown=breakdown, times=times)
        filled += 1
    if filled:
        log.info("rollups_backfilled", days=filled)
    return filled
