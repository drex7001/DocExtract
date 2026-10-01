"""Rollup upserts (Appendix C.1 step 12), inside the caller's tenant transaction: `usage_daily` when the
pipeline finishes an extraction, `field_corrections` baselines then and correction counts on approval."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.analytics.models import FieldCorrection, UsageDaily
from docextract.templates.definition import FieldDef, ItemDef, TemplateDefinition, iter_fields


async def record_usage(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    day: dt.date,
    status: str,
    pages: int,
    llm_cost_usd: Decimal,
    fallback_calls: int,
    document: bool = True,
) -> None:
    """`document=False` for a template test run (D-035): its pages and LLM cost count, but it is no document."""
    counted = int(document)
    values = {
        "documents": counted,
        "pages": pages,
        "auto_completed": counted * int(status == "completed"),
        "needs_review": counted * int(status == "needs_review"),
        "failed": counted * int(status == "failed"),
        "llm_cost_usd": llm_cost_usd,
        "fallback_calls": fallback_calls,
    }
    statement = insert(UsageDaily).values(organization_id=org_id, date=day, **values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[UsageDaily.organization_id, UsageDaily.date],
            set_={name: getattr(UsageDaily, name) + statement.excluded[name] for name in values},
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
