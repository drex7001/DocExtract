"""Customer analytics beyond the overview (§15.1, Appendix D): **Quality** — how often reviewers correct each
template's fields (`field_corrections`), the worst fields and the daily trend — and **Usage** — documents and pages
by day, API key, template and source (`usage_daily`, `usage_breakdown_daily`), with a CSV export. Read from the
rollups only, never by scanning extractions (`analytics:read`).
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from docextract import clock
from docextract.analytics.models import FieldCorrection, UsageBreakdownDaily, UsageDaily
from docextract.auth.deps import OrgContext, require_permission
from docextract.auth.models import ApiKey
from docextract.auth.permissions import Permission
from docextract.extractions.export import csv_chunk
from docextract.ids import encode_public_id
from docextract.templates.models import Template, TemplateVersion

router = APIRouter(prefix="/org", tags=["analytics"])

Reader = Annotated[OrgContext, Depends(require_permission(Permission.ANALYTICS_READ))]
Days = Annotated[int, Query(ge=1, le=366, description="The last N days (UTC), today included.")]
MIN_SAMPLE = 5  # a field needs this many extractions to be among the worst
WORST_FIELDS = 10
SOURCE_NAMES = {"api": "API", "dashboard": "Dashboard uploads", "template_test": "Template tests"}


def _range(days: int) -> tuple[dt.date, dt.date]:
    today = clock.utcnow().astimezone(dt.UTC).date()
    return today - dt.timedelta(days=days - 1), today


# ---- quality ----------------------------------------------------------------------------------------


class FieldQuality(BaseModel):
    path: str = Field(description="`vendor.name`, `line_items[].amount`.")
    extracted: int = Field(description="Results that contained the field (one per finished run).")
    corrected: int = Field(description="Approvals that changed it.")


class TemplateQuality(BaseModel):
    key: str
    name: str
    extracted: int
    corrected: int
    fields: list[FieldQuality] = Field(description="Most corrected first.")


class WorstField(FieldQuality):
    template: str
    template_name: str


class QualityDay(BaseModel):
    date: dt.date
    extracted: int
    corrected: int


class Quality(BaseModel):
    start: dt.date
    end: dt.date
    templates: list[TemplateQuality] = Field(description="Most corrected (relative) first.")
    worst_fields: list[WorstField] = Field(
        description=f"The fields corrected most often (at least {MIN_SAMPLE} extractions)."
    )
    trend: list[QualityDay] = Field(description="Every day of the range, oldest first, zero-filled.")


def _rate(item: FieldQuality | TemplateQuality) -> float:
    return item.corrected / item.extracted if item.extracted else 0.0


@router.get("/quality", operation_id="getQuality")
async def get_quality(org: Reader, days: Days = 30) -> Quality:
    start, end = _range(days)
    async with org.session() as session:
        rows = (
            await session.execute(
                select(
                    Template.key,
                    Template.name,
                    FieldCorrection.field_path,
                    func.sum(FieldCorrection.extracted_count),
                    func.sum(FieldCorrection.corrected_count),
                )
                .join(TemplateVersion, TemplateVersion.id == FieldCorrection.template_version_id)
                .join(Template, Template.id == TemplateVersion.template_id)
                .where(FieldCorrection.date >= start, FieldCorrection.date <= end)
                .group_by(Template.key, Template.name, FieldCorrection.field_path)
            )
        ).all()
        daily = {
            row.date: (int(row.extracted), int(row.corrected))
            for row in (
                await session.execute(
                    select(
                        FieldCorrection.date,
                        func.sum(FieldCorrection.extracted_count).label("extracted"),
                        func.sum(FieldCorrection.corrected_count).label("corrected"),
                    )
                    .where(FieldCorrection.date >= start, FieldCorrection.date <= end)
                    .group_by(FieldCorrection.date)
                )
            ).all()
        }
    by_template: dict[str, TemplateQuality] = {}
    for key, name, path, extracted, corrected in rows:
        template = by_template.setdefault(key, TemplateQuality(key=key, name=name, extracted=0, corrected=0, fields=[]))
        field = FieldQuality(path=path, extracted=int(extracted), corrected=int(corrected))
        template.fields.append(field)
    worst: list[WorstField] = []
    for template in by_template.values():
        # A template's rate is over its fields: how often a field value was corrected.
        template.extracted = sum(field.extracted for field in template.fields)
        template.corrected = sum(field.corrected for field in template.fields)
        template.fields.sort(key=lambda field: (-_rate(field), -field.corrected, field.path))
        worst.extend(
            WorstField(template=template.key, template_name=template.name, **field.model_dump())
            for field in template.fields
            if field.extracted >= MIN_SAMPLE and field.corrected > 0
        )
    worst.sort(key=lambda field: (-_rate(field), -field.corrected, field.template, field.path))
    trend = []
    for offset in range((end - start).days + 1):
        day = start + dt.timedelta(days=offset)
        extracted, corrected = daily.get(day, (0, 0))
        trend.append(QualityDay(date=day, extracted=extracted, corrected=corrected))
    return Quality(
        start=start,
        end=end,
        templates=sorted(by_template.values(), key=lambda template: (-_rate(template), template.key)),
        worst_fields=worst[:WORST_FIELDS],
        trend=trend,
    )


# ---- usage ------------------------------------------------------------------------------------------


class UsageDay(BaseModel):
    date: dt.date
    documents: int
    pages: int


class UsageItem(BaseModel):
    key: str = Field(description="The API key's id (`key_…`; empty for dashboard uploads), template key or source.")
    name: str
    documents: int
    pages: int


class UsageReport(BaseModel):
    start: dt.date
    end: dt.date
    documents: int = Field(description="Processing runs finished in the range (a re-run counts again).")
    pages: int = Field(description="Pages processed in the range (billed pages: see Billing).")
    days: list[UsageDay] = Field(description="Every day of the range, oldest first, zero-filled.")
    by_api_key: list[UsageItem]
    by_template: list[UsageItem]
    by_source: list[UsageItem]


async def _breakdown(session: AsyncSession, start: dt.date, end: dt.date) -> dict[str, list[UsageItem]]:
    rows = (
        await session.execute(
            select(
                UsageBreakdownDaily.dimension,
                UsageBreakdownDaily.key,
                func.sum(UsageBreakdownDaily.documents),
                func.sum(UsageBreakdownDaily.pages),
            )
            .where(UsageBreakdownDaily.date >= start, UsageBreakdownDaily.date <= end)
            .group_by(UsageBreakdownDaily.dimension, UsageBreakdownDaily.key)
        )
    ).all()
    names = await _names(session, [(dimension, key) for dimension, key, _, _ in rows])
    grouped: dict[str, list[UsageItem]] = defaultdict(list)
    for dimension, key, documents, pages in rows:
        public_key, name = names.get((dimension, key), (key, key))
        grouped[dimension].append(UsageItem(key=public_key, name=name, documents=int(documents), pages=int(pages)))
    for items in grouped.values():
        items.sort(key=lambda item: (-item.pages, -item.documents, item.name))
    return grouped


async def _names(session: AsyncSession, keys: list[tuple[str, str]]) -> dict[tuple[str, str], tuple[str, str]]:
    """Display names: API keys by name and prefix (revoked or deleted ones too), templates by name."""
    names: dict[tuple[str, str], tuple[str, str]] = {}
    key_ids = [key for dimension, key in keys if dimension == "api_key" and key]
    if key_ids:
        for row in (await session.execute(select(ApiKey).where(ApiKey.id.in_(key_ids)))).scalars():
            names[("api_key", str(row.id))] = (encode_public_id("key", row.id), f"{row.name} ({row.prefix}…)")
    names[("api_key", "")] = ("", "No API key (dashboard)")
    template_keys = {key for dimension, key in keys if dimension == "template"}
    if template_keys:
        rows = (
            await session.execute(
                select(Template.key, Template.name)
                .where(Template.key.in_(template_keys))
                .order_by(Template.organization_id.is_(None))  # the org's own name first
            )
        ).all()
        for key, name in rows:
            names.setdefault(("template", key), (key, name))
    for source, name in SOURCE_NAMES.items():
        names[("source", source)] = (source, name)
    return names


async def usage_report(session: AsyncSession, days: int) -> UsageReport:
    start, end = _range(days)
    daily = {
        row.date: row
        for row in (
            await session.execute(select(UsageDaily).where(UsageDaily.date >= start, UsageDaily.date <= end))
        ).scalars()
    }
    series = []
    for offset in range((end - start).days + 1):
        day = start + dt.timedelta(days=offset)
        row = daily.get(day)
        series.append(UsageDay(date=day, documents=row.documents if row else 0, pages=row.pages if row else 0))
    grouped = await _breakdown(session, start, end)
    return UsageReport(
        start=start,
        end=end,
        documents=sum(day.documents for day in series),
        pages=sum(day.pages for day in series),
        days=series,
        by_api_key=grouped.get("api_key", []),
        by_template=grouped.get("template", []),
        by_source=grouped.get("source", []),
    )


@router.get("/usage", operation_id="getUsageReport")
async def get_usage_report(org: Reader, days: Days = 30) -> UsageReport:
    async with org.session() as session:
        return await usage_report(session, days)


@router.get(
    "/usage/export",
    operation_id="exportUsage",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}, "description": "One row per day and API key / template / source."}},
)
async def export_usage(org: Reader, days: Days = 30) -> Response:
    """CSV: `date, dimension, key, name, documents, pages`, one row per day and API key, template and source."""
    start, end = _range(days)
    async with org.session() as session:
        rows = (
            await session.execute(
                select(UsageBreakdownDaily)
                .where(UsageBreakdownDaily.date >= start, UsageBreakdownDaily.date <= end)
                .order_by(UsageBreakdownDaily.date, UsageBreakdownDaily.dimension, UsageBreakdownDaily.key)
            )
        ).scalars()
        items = list(rows)
        names = await _names(session, [(row.dimension, row.key) for row in items])
    lines: list[list[object]] = [["date", "dimension", "key", "name", "documents", "pages"]]
    for row in items:
        public_key, name = names.get((row.dimension, row.key), (row.key, row.key))
        lines.append([row.date.isoformat(), row.dimension, public_key, name, row.documents, row.pages])
    return Response(
        csv_chunk(lines, first=True),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="docextract-usage-{start}-{end}.csv"',
            "Cache-Control": "no-store",
        },
    )
