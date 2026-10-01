"""Customer analytics (M9, §15.1): the breakdown and processing-time rollups the pipeline writes, the overview's
percentiles, the Quality and Usage pages, the usage CSV, and the hourly backfill of missing rollup days."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select, text

from docextract import clock
from docextract.analytics import backfill, rollups
from docextract.analytics.models import FieldCorrection, ProcessingTimeDaily, UsageBreakdownDaily, UsageDaily
from docextract.analytics.routes import percentile_bound
from docextract.auth.permissions import Role
from docextract.db.engine import Database
from docextract.extractions.models import Extraction
from docextract.ids import uuid7
from docextract.templates.models import Template, TemplateVersion

from . import apiutil, pipelineutil
from .authutil import ClientFactory
from .dashboardutil import join, make_world, process

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0009_dashboards.py"


def test_rollup_buckets_match_the_migration() -> None:
    match = re.search(r"BUCKETS_S = \(([^)]*)\)", MIGRATION.read_text())
    assert match is not None
    assert tuple(int(part) for part in match.group(1).split(",")) == rollups.DURATION_BUCKETS_S
    assert [rollups.duration_bucket(s) for s in (0, 1.9, 2, 59.9, 60, 3599, 3600, 99999)] == [
        0,
        0,
        1,
        9,
        10,
        16,
        17,
        17,
    ]


async def test_width_bucket_agrees_with_python(app_db: Database) -> None:
    bounds = ", ".join(str(bound) for bound in rollups.DURATION_BUCKETS_S)
    async with app_db.engine.connect() as connection:
        for seconds in (0.0, 1.5, 2.0, 7.0, 44.9, 45.0, 600.0, 5000.0):
            sql = f"SELECT width_bucket(CAST(:s AS numeric), ARRAY[{bounds}]::numeric[])"
            bucket = (await connection.execute(text(sql), {"s": seconds})).scalar_one()
            assert bucket == rollups.duration_bucket(seconds), seconds


def test_percentiles_from_buckets() -> None:
    assert percentile_bound({}, 0.5) is None
    assert percentile_bound({1: 10}, 0.5) == 4  # [2, 4) s
    counts = {0: 50, 3: 45, 9: 4, 17: 1}  # 100 runs
    assert (percentile_bound(counts, 0.5), percentile_bound(counts, 0.95), percentile_bound(counts, 0.99)) == (2, 8, 60)
    assert percentile_bound({17: 3}, 0.5) is None  # slower than an hour


async def test_runs_are_broken_down_and_timed(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    dashboard = await world.upload("born-digital", template="invoice")
    await process(world, app_db, dashboard, pipelineutil.fake_llm({"extract": ["a"]}))
    # An API upload, from a key whose name would be a spreadsheet formula.
    key, key_id = await apiutil.create_api_key(admin_db, world.org.id)
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(text("UPDATE api_keys SET name = '=HYPERLINK(1)' WHERE id = :id"), {"id": key_id})
    client = await make_client(app=world.app)
    body, content_type = apiutil.multipart(
        [
            ("template", None, None, b"invoice"),
            ("file", "a.pdf", "application/pdf", pipelineutil.seed_document("encrypted-pdf")),
        ]
    )
    uploaded = await client.post(
        "/v1/extractions", content=body, headers={**apiutil.bearer(key), "Content-Type": content_type}
    )
    assert uploaded.status_code == 202, uploaded.text
    await process(world, app_db, uploaded.json()["id"])

    today = clock.utcnow().date()
    async with admin_db.sessionmaker() as session:
        rows = (
            await session.execute(
                select(UsageBreakdownDaily).where(UsageBreakdownDaily.organization_id == world.org.id)
            )
        ).scalars()
        breakdown = {(row.dimension, row.key): (row.documents, row.pages) for row in rows}
        times = (
            await session.execute(
                select(ProcessingTimeDaily).where(ProcessingTimeDaily.organization_id == world.org.id)
            )
        ).scalars()
        timed = sum(row.count for row in times)
    assert breakdown[("source", "dashboard")] == (1, 1)
    assert breakdown[("source", "api")] == (1, 0)  # the encrypted PDF failed: no pages
    assert breakdown[("api_key", "")] == (1, 1)
    assert breakdown[("api_key", str(key_id))] == (1, 0)
    assert breakdown[("template", "invoice")] == (2, 1)
    assert timed == 2

    overview = (await world.get("/org/overview")).json()
    assert overview["processing_time"]["runs"] == 2
    assert overview["processing_time"]["p50_s"] == 2  # tests finish in well under two seconds

    reviewer = await join(world, make_client, admin_db, Role.REVIEWER)
    usage = (await reviewer.get("/org/usage", params={"days": 7})).json()
    assert (usage["start"], usage["end"]) == ((today - dt.timedelta(days=6)).isoformat(), today.isoformat())
    assert len(usage["days"]) == 7
    assert usage["days"][-1] == {"date": today.isoformat(), "documents": 2, "pages": 1}
    assert (usage["documents"], usage["pages"]) == (2, 1)
    names = {item["name"] for item in usage["by_api_key"]}
    assert names == {"No API key (dashboard)", f"=HYPERLINK(1) ({key[:16]}…)"}
    assert {item["name"] for item in usage["by_source"]} == {"API", "Dashboard uploads"}
    assert usage["by_template"] == [{"key": "invoice", "name": "Invoice", "documents": 2, "pages": 1}]

    export = await reviewer.get("/org/usage/export", params={"days": 7})
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/csv")
    assert export.content.startswith(b"\xef\xbb\xbf")
    lines = list(csv.reader(io.StringIO(export.content.decode("utf-8-sig"))))
    assert lines[0] == ["date", "dimension", "key", "name", "documents", "pages"]
    assert [today.isoformat(), "template", "invoice", "Invoice", "2", "1"] in lines
    hostile = next(line for line in lines if line[1] == "api_key" and line[2])
    assert hostile[3].startswith("'=")  # the formula-injection guard


async def test_quality_ranks_templates_and_fields(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    today = clock.utcnow().date()
    async with admin_db.sessionmaker() as session, session.begin():
        version = (
            await session.execute(
                select(TemplateVersion.id)
                .join(Template, Template.id == TemplateVersion.template_id)
                .where(Template.key == "invoice", Template.organization_id.is_(None))
                .order_by(TemplateVersion.version.desc())
                .limit(1)
            )
        ).scalar_one()
        for path, day, extracted, corrected in (
            ("total", today, 10, 4),
            ("total", today - dt.timedelta(days=2), 10, 1),
            ("vendor.name", today, 20, 1),
            ("invoice_number", today, 3, 3),  # too few to rank
            ("currency", today - dt.timedelta(days=40), 50, 50),  # out of range
        ):
            session.add(
                FieldCorrection(
                    organization_id=world.org.id,
                    template_version_id=version,
                    field_path=path,
                    date=day,
                    extracted_count=extracted,
                    corrected_count=corrected,
                )
            )
    quality = (await world.get("/org/quality", params={"days": 30})).json()
    [invoice] = quality["templates"]
    assert (invoice["key"], invoice["extracted"], invoice["corrected"]) == ("invoice", 43, 9)
    assert [field["path"] for field in invoice["fields"]] == ["invoice_number", "total", "vendor.name"]
    assert [(field["path"], field["corrected"]) for field in quality["worst_fields"]] == [
        ("total", 5),
        ("vendor.name", 1),
    ]
    assert len(quality["trend"]) == 30
    assert quality["trend"][-1] == {"date": today.isoformat(), "extracted": 33, "corrected": 8}
    assert quality["trend"][-3]["corrected"] == 1


async def test_backfill_fills_missing_days_only(admin_db: Database, app_db: Database) -> None:
    org = await apiutil.create_api_org(admin_db)
    now = clock.utcnow()
    yesterday = now - dt.timedelta(days=1)
    day = yesterday.astimezone(dt.UTC).date()
    async with admin_db.sessionmaker() as session, session.begin():
        for status, reasons, pages in (("completed", [], 2), ("approved", ["validation_failed"], 1), ("failed", [], 3)):
            session.add(
                Extraction(
                    id=uuid7(),
                    organization_id=org.id,
                    source="api",
                    mode="live",
                    template_key="invoice",
                    status=status,
                    review_reasons=reasons,
                    file_mime="application/pdf",
                    file_size=1,
                    page_count=pages,
                    llm_cost_usd=Decimal("0.001"),
                    queued_at=yesterday - dt.timedelta(seconds=5),
                    completed_at=yesterday,
                    created_at=yesterday - dt.timedelta(seconds=5),
                )
            )
    assert await backfill.backfill(app_db, now) >= 1
    async with admin_db.sessionmaker() as session:
        usage = (
            await session.execute(
                select(UsageDaily).where(UsageDaily.organization_id == org.id, UsageDaily.date == day)
            )
        ).scalar_one()
        breakdown = (
            await session.execute(
                select(UsageBreakdownDaily).where(
                    UsageBreakdownDaily.organization_id == org.id, UsageBreakdownDaily.dimension == "source"
                )
            )
        ).scalar_one()
        bucket = (
            await session.execute(select(ProcessingTimeDaily).where(ProcessingTimeDaily.organization_id == org.id))
        ).scalar_one()
    assert (usage.documents, usage.pages, usage.auto_completed, usage.needs_review, usage.failed) == (3, 6, 1, 1, 1)
    assert usage.llm_cost_usd == Decimal("0.003")
    assert (breakdown.key, breakdown.documents, breakdown.pages) == ("api", 3, 6)
    assert (bucket.bucket, bucket.count) == (2, 3)  # 5 s: [4, 6)

    # Existing rows are never changed; a second run finds nothing to do for this organization.
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            text("UPDATE usage_daily SET documents = 99 WHERE organization_id = :org"), {"org": org.id}
        )
    await backfill.backfill(app_db, now)
    async with admin_db.sessionmaker() as session:
        documents = (
            await session.execute(select(UsageDaily.documents).where(UsageDaily.organization_id == org.id))
        ).scalar_one()
    assert documents == 99
