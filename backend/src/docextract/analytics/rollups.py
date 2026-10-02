"""Rollup upserts (Appendix C.1 step 12), inside the caller's tenant transaction: `usage_daily`,
`usage_breakdown_daily` and `processing_times_daily` when the pipeline finishes a run (or a template test run),
`field_corrections` baselines then and correction counts on approval."""

from __future__ import annotations

import datetime as dt
import uuid
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.analytics.models import FieldCorrection, ProcessingTimeDaily, UsageBreakdownDaily, UsageDaily
from docextract.templates.definition import FieldDef, ItemDef, TemplateDefinition, iter_fields

# Upper bounds (seconds) of the processing-time histogram; bucket `i` holds times in [BOUNDS[i-1], BOUNDS[i]), the
# last one everything slower. Same as migration 0009 (Postgres `width_bucket` with these lower bounds).
DURATION_BUCKETS_S: tuple[int, ...] = (2, 4, 6, 8, 10, 15, 20, 30, 45, 60, 90, 120, 180, 300, 600, 1800, 3600)


def duration_bucket(seconds: float) -> int:
    return bisect_right(DURATION_BUCKETS_S, max(seconds, 0.0))


@dataclass(frozen=True)
class Origin:
    """Where a run came from, for `usage_breakdown_daily`: the upload's source (`api`, `dashboard`, or
    `template_test`), its API key (none for the dashboard) and the template it ran with."""

    source: str
    api_key_id: uuid.UUID | None
    template_key: str


async def record_usage(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    day: dt.date,
    status: str,
    pages: int,
    llm_cost_usd: Decimal,
    fallback_calls: int,
    byo_llm_cost_usd: Decimal = Decimal(0),
    document: bool = True,
    origin: Origin | None = None,
    duration_s: float | None = None,
) -> None:
    """`document=False` for a template test run (D-035): its pages and LLM cost count, but it is no document.
    `origin` adds the run to the breakdown by API key, template and source; `duration_s` (queued → finished) to
    the processing-time histogram."""
    counted = int(document)
    if origin is not None:
        await _breakdown(session, org_id, day, origin, counted, pages, llm_cost_usd)
    if duration_s is not None:
        statement = insert(ProcessingTimeDaily).values(
            organization_id=org_id, date=day, bucket=duration_bucket(duration_s), count=1
        )
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[
                    ProcessingTimeDaily.organization_id,
                    ProcessingTimeDaily.date,
                    ProcessingTimeDaily.bucket,
                ],
                set_={"count": ProcessingTimeDaily.count + statement.excluded.count},
            )
        )
    values = {
        "documents": counted,
        "pages": pages,
        "auto_completed": counted * int(status == "completed"),
        "needs_review": counted * int(status == "needs_review"),
        "failed": counted * int(status == "failed"),
        "llm_cost_usd": llm_cost_usd,
        "byo_llm_cost_usd": byo_llm_cost_usd,
        "fallback_calls": fallback_calls,
    }
    statement = insert(UsageDaily).values(organization_id=org_id, date=day, **values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[UsageDaily.organization_id, UsageDaily.date],
            set_={name: getattr(UsageDaily, name) + statement.excluded[name] for name in values},
        )
    )


async def _breakdown(
    session: AsyncSession,
    org_id: uuid.UUID,
    day: dt.date,
    origin: Origin,
    documents: int,
    pages: int,
    llm_cost_usd: Decimal,
) -> None:
    keys = {
        "source": origin.source,
        "api_key": str(origin.api_key_id) if origin.api_key_id else "",
        "template": origin.template_key[:64],
    }
    rows = [
        {
            "organization_id": org_id,
            "date": day,
            "dimension": dimension,
            "key": key,
            "documents": documents,
            "pages": pages,
            "llm_cost_usd": llm_cost_usd,
        }
        for dimension, key in keys.items()
    ]
    statement = insert(UsageBreakdownDaily).values(rows)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                UsageBreakdownDaily.organization_id,
                UsageBreakdownDaily.date,
                UsageBreakdownDaily.dimension,
                UsageBreakdownDaily.key,
            ],
            set_={
                name: getattr(UsageBreakdownDaily, name) + statement.excluded[name]
                for name in ("documents", "pages", "llm_cost_usd")
            },
        )
    )


def _is_leaf(field: FieldDef | ItemDef) -> bool:
    if field.fields is not None:
        return False
    items = field.items if isinstance(field, FieldDef) else None
    return items is None or items.fields is None  # arrays of scalars are leaves too


def field_paths(definition: TemplateDefinition) -> list[str]:
    """Leaf fields (`vendor.name`, `line_items[].amount`): the unit of correction statistics."""
    return [entry.path for entry in iter_fields(definition.fields) if _is_leaf(entry.field)]


def _values_at(data: Any, path: str) -> list[Any]:
    """Every value at a path; `[]` segments fan out over array items (by position)."""
    current: list[Any] = [data]
    for part in path.split("."):
        is_array = part.endswith("[]")
        key = part.removesuffix("[]")
        following: list[Any] = []
        for value in current:
            child = value.get(key) if isinstance(value, dict) else None
            if is_array:
                following.extend(child if isinstance(child, list) else [None])
            else:
                following.append(child)
        current = following
    return current


def corrected_paths(definition: TemplateDefinition, before: dict[str, Any] | None, after: dict[str, Any]) -> list[str]:
    """Leaf fields whose values differ between the pipeline's result and a human correction."""
    return [path for path in field_paths(definition) if _values_at(before or {}, path) != _values_at(after, path)]


async def _bump(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    template_version_id: uuid.UUID,
    day: dt.date,
    paths: list[str],
    column: str,
) -> None:
    if not paths:
        return
    rows = [
        {
            "organization_id": org_id,
            "template_version_id": template_version_id,
            "field_path": path,
            "date": day,
            column: 1,
        }
        for path in paths
    ]
    statement = insert(FieldCorrection).values(rows)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                FieldCorrection.organization_id,
                FieldCorrection.template_version_id,
                FieldCorrection.field_path,
                FieldCorrection.date,
            ],
            set_={column: getattr(FieldCorrection, column) + statement.excluded[column]},
        )
    )


async def record_extracted_fields(
    session: AsyncSession, *, org_id: uuid.UUID, template_version_id: uuid.UUID, day: dt.date, paths: list[str]
) -> None:
    await _bump(
        session, org_id=org_id, template_version_id=template_version_id, day=day, paths=paths, column="extracted_count"
    )


async def record_corrected_fields(
    session: AsyncSession, *, org_id: uuid.UUID, template_version_id: uuid.UUID, day: dt.date, paths: list[str]
) -> None:
    await _bump(
        session, org_id=org_id, template_version_id=template_version_id, day=day, paths=paths, column="corrected_count"
    )
