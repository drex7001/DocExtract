"""Extraction persistence. Every function runs inside the caller's tenant-scoped transaction
(`tenant_session`), so RLS confines it to one organization.

`insert_extraction` writes the row, reserves credits (run 1), records the idempotency key and enqueues
`process_extraction` in one transaction (ARCHITECTURE.md §9): a crash can't leave a row without a
job or a job without a row.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.billing.credits import Charge, Credits
from docextract.errors import APIError
from docextract.extractions.models import Extraction, ExtractionResult, IdempotencyKey
from docextract.extractions.wire import search_text
from docextract.queue.jobqueue import JobQueue, job_for
from docextract.templates.models import Template, TemplateVersion
from docextract.templates.service import ResolvedTemplate, purge_sample_tests

TEST_KEY_DAILY_PAGES = 50  # per organization per UTC day (§6.2, D-014)
IDEMPOTENCY_TTL = timedelta(hours=24)


def utc_midnight(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


async def test_pages_today(session: AsyncSession, org_id: uuid.UUID, now: datetime) -> int:
    total = (
        await session.execute(
            select(func.coalesce(func.sum(func.coalesce(Extraction.page_count, 1)), 0)).where(
                Extraction.organization_id == org_id,
                Extraction.mode == "test",
                Extraction.created_at >= utc_midnight(now),
            )
        )
    ).scalar_one()
    return int(total)


async def check_test_key_cap(session: AsyncSession, org_id: uuid.UUID, pages: int, now: datetime) -> None:
    # Serialize concurrent test uploads of one org so they can't overshoot the cap together.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock, 0))"), {"lock": f"dx-test-cap:{org_id}"}
    )
    used = await test_pages_today(session, org_id, now)
    if used + pages > TEST_KEY_DAILY_PAGES:
        raise APIError(
            403,
            "test_key_limit_reached",
            f"Test keys are limited to {TEST_KEY_DAILY_PAGES} pages per day per organization "
            f"({used} used today). Use a live key or try again tomorrow (UTC).",
            pages_used_today=used,
            daily_limit=TEST_KEY_DAILY_PAGES,
        )


async def find_idempotent(session: AsyncSession, key: str, now: datetime) -> IdempotencyKey | None:
    """The unexpired record of this org's `Idempotency-Key`, if any."""
    return (
        await session.execute(select(IdempotencyKey).where(IdempotencyKey.key == key, IdempotencyKey.expires_at > now))
    ).scalar_one_or_none()


@dataclass(frozen=True)
class NewExtraction:
    id: uuid.UUID
    org_id: uuid.UUID
    api_key_id: uuid.UUID | None
    user_id: uuid.UUID | None
    source: str
    mode: str
    template_key: str
    template: ResolvedTemplate | None
    file_name: str | None
    file_mime: str
    file_size: int
    file_sha256: str
    storage_key: str
    page_count: int | None
    idempotency_key: str | None
    webhook_url: str | None
    metadata: dict[str, Any] = field(default_factory=dict)
    # The organization's own bucket the file was written to (M10); None: the platform store.
    storage_config_id: uuid.UUID | None = None

    @property
    def reserved_pages(self) -> int:
        """Pages reserved at upload: the exact count, or 1 when a PDF can't be opened (D-014)."""
        return self.page_count or 1


async def insert_extraction(
    session: AsyncSession,
    *,
    new: NewExtraction,
    credits: Credits,
    job_queue: JobQueue,
    now: datetime,
    priority: int = 0,
) -> Extraction:
    # Imported here: the task module imports the whole queue app, which imports this package.
    from docextract.queue.tasks import process_extraction

    if new.mode == "test":
        await check_test_key_cap(session, new.org_id, new.reserved_pages, now)
    extraction = Extraction(
        id=new.id,
        organization_id=new.org_id,
        api_key_id=new.api_key_id,
        user_id=new.user_id,
        source=new.source,
        mode=new.mode,
        template_key=new.template_key,
        template_version_id=new.template.version_id if new.template else None,
        status="queued",
        file_name=new.file_name,
        file_mime=new.file_mime,
        file_size=new.file_size,
        file_sha256=new.file_sha256,
        storage_key=new.storage_key,
        storage_config_id=new.storage_config_id,
        page_count=new.page_count,
        idempotency_key=new.idempotency_key,
        search_text=search_text(new.file_name, None, None),
        meta_data=new.metadata,
        webhook_url=new.webhook_url,
        billed_pages=new.reserved_pages if new.mode == "live" else 0,
        queued_at=now,
        created_at=now,
    )
    session.add(extraction)
    await session.flush()
    if new.mode == "live":
        await credits.reserve(session, org_id=new.org_id, charge=Charge.extraction(new.id, 1), pages=new.reserved_pages)
    if new.idempotency_key is not None:
        # An expired record still holds the (org, key) slot until the purge task runs: free it.
        await session.execute(
            delete(IdempotencyKey).where(IdempotencyKey.key == new.idempotency_key, IdempotencyKey.expires_at <= now)
        )
        session.add(
            IdempotencyKey(
                organization_id=new.org_id,
                key=new.idempotency_key,
                file_sha256=new.file_sha256,
                extraction_id=new.id,
                expires_at=now + IDEMPOTENCY_TTL,
                created_at=now,
            )
        )
        await session.flush()  # a concurrent duplicate key fails here (unique per org)
    job = job_for(process_extraction, org_id=str(new.org_id), extraction_id=str(new.id))
    await job_queue.defer_in_tx(session, replace(job, priority=priority))
    return extraction


async def get_extraction(session: AsyncSession, extraction_id: uuid.UUID) -> Extraction | None:
    """A live (not deleted) extraction of the current org."""
    return (
        await session.execute(select(Extraction).where(Extraction.id == extraction_id, Extraction.deleted_at.is_(None)))
    ).scalar_one_or_none()


@dataclass(frozen=True)
class CurrentResult:
    """`result`: what the API returns as `data` — the latest corrected result, else the latest validated
    one (Appendix A.1); `machine`: the latest validated result, whose provider/model/fallback are `meta`."""

    result: ExtractionResult
    machine: ExtractionResult | None


async def current_results(session: AsyncSession, extraction_ids: list[uuid.UUID]) -> dict[uuid.UUID, CurrentResult]:
    """Results of each extraction's current run (a re-run starts a new one, D-033)."""
    if not extraction_ids:
        return {}
    rows = (
        await session.execute(
            select(ExtractionResult)
            .join(
                Extraction,
                (Extraction.id == ExtractionResult.extraction_id) & (Extraction.run == ExtractionResult.run),
            )
            .where(
                ExtractionResult.extraction_id.in_(extraction_ids),
                ExtractionResult.kind.in_(("validated", "corrected")),
            )
            .order_by(ExtractionResult.created_at.desc(), ExtractionResult.id.desc())
        )
    ).scalars()
    corrected: dict[uuid.UUID, ExtractionResult] = {}
    validated: dict[uuid.UUID, ExtractionResult] = {}
    for row in rows:  # newest first: keep the first of each kind
        (corrected if row.kind == "corrected" else validated).setdefault(row.extraction_id, row)
    current: dict[uuid.UUID, CurrentResult] = {}
    for extraction_id in {*corrected, *validated}:
        machine = validated.get(extraction_id)
        chosen = corrected.get(extraction_id) or machine
        assert chosen is not None
        current[extraction_id] = CurrentResult(chosen, machine)
    return current


async def template_versions(session: AsyncSession, version_ids: set[uuid.UUID]) -> dict[uuid.UUID, ResolvedTemplate]:
    if not version_ids:
        return {}
    rows = (
        await session.execute(
            select(Template, TemplateVersion)
            .join(TemplateVersion, TemplateVersion.template_id == Template.id)
            .where(TemplateVersion.id.in_(version_ids))
        )
    ).all()
    return {
        version.id: ResolvedTemplate(
            template_id=template.id,
            version_id=version.id,
            key=template.key,
            name=template.name,
            document_type=template.document_type,
            version=version.version,
            built_in=template.organization_id is None,
            definition=version.definition,
            compiled_schema=version.compiled_schema,
        )
        for template, version in rows
    }


async def tombstone(session: AsyncSession, extraction: Extraction, now: datetime) -> None:
    """DELETE /v1/extractions/{id}: results gone, client data cleared, a metadata row kept (D-026)."""
    await session.execute(delete(ExtractionResult).where(ExtractionResult.extraction_id == extraction.id))
    await session.execute(delete(IdempotencyKey).where(IdempotencyKey.extraction_id == extraction.id))
    await purge_sample_tests(session, extraction.id, now)
    extraction.deleted_at = now
    extraction.file_name = None
    extraction.file_sha256 = None
    extraction.storage_key = None
    extraction.meta_data = {}
    extraction.webhook_url = None
    extraction.search_text = None
