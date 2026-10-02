"""What people do to an extraction — approve, correct, re-run, delete — and the retention purge. Shared
by the public API (`/v1/extractions`, API keys) and the dashboard (`/api/internal/extractions`, sessions);
every function runs in the caller's tenant-scoped transaction unless it says otherwise.

Re-run (D-033): the same extraction is processed again as a new *run* — the pipeline appends results for
it, and only the current run's results are the extraction's result (earlier runs, and corrections made
to them, stay in the history). A re-run reserves the pages again (§14.4: user re-runs are charged), may
switch template / version and may use the `escalate` route directly; webhooks fire again when it ends.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.analytics import rollups
from docextract.audit.service import record
from docextract.billing.credits import Charge, Credits, InsufficientCreditsError
from docextract.errors import APIError
from docextract.extractions import service
from docextract.extractions.models import RUNNING_STATUSES, Extraction, ExtractionResult
from docextract.extractions.representation import public_id
from docextract.extractions.wire import search_text
from docextract.logs import get_logger
from docextract.queue.jobqueue import JobQueue
from docextract.storage.base import StorageUnavailableError
from docextract.storage.byo import StoreResolver
from docextract.storage.keys import extraction_prefix
from docextract.templates.service import AUTO, ResolvedTemplate, purge_sample_tests, version_by_id
from docextract.templates.validation import conform, normalize, validate
from docextract.webhooks import service as webhooks

log = get_logger("docextract.extractions")

NOT_FOUND = "Extraction not found."
APPROVABLE = ("completed", "needs_review")
LlmRoute = Literal["extract", "escalate"]
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass(frozen=True)
class Actor:
    """Who acts: a dashboard user or an API key (audit log, `created_by`, `approved_by`)."""

    user_id: uuid.UUID | None = None
    api_key_id: uuid.UUID | None = None
    ip: str | None = None


async def load(session: AsyncSession, extraction_id: uuid.UUID, *, for_update: bool = False) -> Extraction:
    """A live extraction of the session's organization, or 404."""
    query = select(Extraction).where(Extraction.id == extraction_id, Extraction.deleted_at.is_(None))
    extraction = (await session.execute(query.with_for_update() if for_update else query)).scalar_one_or_none()
    if extraction is None:
        raise APIError(404, "not_found", NOT_FOUND)
    return extraction


async def template_of(session: AsyncSession, extraction: Extraction) -> ResolvedTemplate | None:
    if extraction.template_version_id is None:
        return None
    return await version_by_id(session, extraction.template_version_id)


async def _audit(
    session: AsyncSession, action: str, extraction: Extraction, actor: Actor, meta: dict[str, Any] | None = None
) -> None:
    await record(
        session,
        action,
        organization_id=extraction.organization_id,
        actor_user_id=actor.user_id,
        actor_api_key_id=actor.api_key_id,
        subject=public_id(extraction),
        meta=meta,
        ip=actor.ip,
    )


# ---- corrections and approval ------------------------------------------------------------------------


async def save_correction(
    session: AsyncSession,
    *,
    extraction: Extraction,
    template: ResolvedTemplate | None,
    data: dict[str, Any],
    actor: Actor,
    now: datetime,
) -> ExtractionResult:
    """Check `data` against the template and store it as the current run's corrected result."""
    if template is None:
        raise APIError(400, "invalid_request", "This extraction has no template to validate data against.")
    definition = template.parsed()
    problems = conform(definition, data)
    if problems:
        raise APIError(400, "invalid_request", "`data` does not match the template.", details=problems)
    normalized = normalize(definition, data)
    row = ExtractionResult(
        organization_id=extraction.organization_id,
        extraction_id=extraction.id,
        kind="corrected",
        data=normalized,
        validation=validate(definition, normalized).as_json(),
        run=extraction.run,
        created_by=actor.user_id,
        created_at=now,
    )
    session.add(row)
    extraction.search_text = search_text(extraction.file_name, definition, normalized)
    await session.flush()
    return row


async def approve(
    session: AsyncSession,
    job_queue: JobQueue,
    *,
    extraction: Extraction,
    data: dict[str, Any] | None,
    actor: Actor,
    now: datetime,
) -> None:
    """Approve a `completed` / `needs_review` extraction (row-locked by the caller), optionally with corrected
    data. Approving again without data is a no-op. The fields the run's corrections changed count towards the
    correction statistics (`field_corrections`)."""
    if extraction.status == "approved" and data is None:
        return
    if extraction.status not in APPROVABLE:
        raise APIError(
            400,
            "invalid_request",
            f"Only completed or needs_review extractions can be approved (this one is {extraction.status}).",
            status=extraction.status,
        )
    template = await template_of(session, extraction)
    if data is not None:
        await save_correction(session, extraction=extraction, template=template, data=data, actor=actor, now=now)
    current = (await service.current_results(session, [extraction.id])).get(extraction.id)
    corrected = current is not None and current.result.kind == "corrected"
    if corrected and template is not None and current is not None:
        baseline = current.machine.data if current.machine else None
        await rollups.record_corrected_fields(
            session,
            org_id=extraction.organization_id,
            template_version_id=template.version_id,
            day=now.date(),
            paths=rollups.corrected_paths(template.parsed(), baseline, current.result.data or {}),
        )
    extraction.status = "approved"
    extraction.approved_at = now
    extraction.approved_by = actor.user_id
    await webhooks.enqueue_extraction_event(
        session, job_queue, extraction=extraction, event="extraction.approved", now=now
    )
    await _audit(session, "extraction.approved", extraction, actor, {"corrected": corrected})
    await session.flush()


# ---- re-run ------------------------------------------------------------------------------------------


async def rerun(
    session: AsyncSession,
    job_queue: JobQueue,
    credits: Credits,
    *,
    extraction: Extraction,
    template: ResolvedTemplate | None,
    route: LlmRoute,
    actor: Actor,
    now: datetime,
    priority: int = 0,
) -> None:
    """Queue a new run of the extraction (row-locked by the caller) with `template` (None: classify, `auto`)."""
    # Imported here: the task module imports the whole queue app, which imports this package.
    from docextract.queue.jobqueue import job_for
    from docextract.queue.tasks import process_extraction

    if extraction.status in RUNNING_STATUSES:
        raise APIError(400, "invalid_request", "The extraction is still being processed.", status=extraction.status)
    if extraction.storage_key is None:
        raise APIError(
            400, "invalid_request", "The original file is no longer stored (retention period), so it can't be re-run."
        )
    pages = extraction.page_count or 1
    if extraction.mode == "test":
        await service.check_test_key_cap(session, extraction.organization_id, pages, now)
    else:
        try:
            await credits.reserve(
                session,
                org_id=extraction.organization_id,
                charge=Charge.extraction(extraction.id, extraction.run + 1),
                pages=pages,
            )
        except InsufficientCreditsError as exc:
            raise APIError(
                402,
                "insufficient_credits",
                "Not enough page credits to re-run this document.",
                pages_required=exc.pages_required,
                pages_remaining=exc.pages_remaining,
            ) from None
        extraction.billed_pages += pages  # the reservation shows as used until the run settles it
    previous = {"template": extraction.template_key, "run": extraction.run}
    extraction.run += 1
    extraction.status = "queued"
    extraction.template_key = template.key if template else AUTO
    extraction.template_version_id = template.version_id if template else None
    extraction.llm_route = route
    extraction.run_llm_cost_usd = Decimal(0)
    extraction.review_reasons = []
    extraction.failure_code = None
    extraction.failure_message = None
    extraction.classification = None
    extraction.unavailable_since = None
    extraction.queued_at = now
    extraction.started_at = None
    extraction.completed_at = None
    extraction.approved_at = None
    extraction.approved_by = None
    extraction.search_text = search_text(extraction.file_name, None, None)
    job = job_for(process_extraction, org_id=str(extraction.organization_id), extraction_id=str(extraction.id))
    await job_queue.defer_in_tx(session, replace(job, priority=priority))
    await _audit(
        session,
        "extraction.rerun",
        extraction,
        actor,
        {
            "run": extraction.run,
            "template": extraction.template_key,
            "version": template.version if template else None,
            "route": route,
            "previous_template": previous["template"],
        },
    )
    await session.flush()


# ---- delete and retention purge ----------------------------------------------------------------------


async def delete(
    open_session: SessionFactory,
    stores: StoreResolver,
    credits: Credits,
    *,
    org_id: uuid.UUID,
    extraction_id: uuid.UUID,
    actor: Actor,
    now: datetime,
) -> Extraction:
    """Purge the stored files, then the results (a metadata tombstone stays, D-026). Opens its own
    transactions: storage is emptied between them, so nothing is left pointing at deleted files. A document
    deleted before its run finished is not charged: the run's reservation is released (§14.4)."""
    try:
        async with open_session() as session:
            extraction = await load(session, extraction_id)
            store = await stores.get(session, extraction.storage_config_id)
        await store.delete_prefix(extraction_prefix(org_id, extraction.id))
    except StorageUnavailableError as exc:
        log.error("delete_storage_unavailable", error=str(exc))
        raise APIError(503, "storage_unavailable", "Storage is temporarily unavailable. Retry later.") from None
    async with open_session() as session:
        extraction = await load(session, extraction_id, for_update=True)
        if extraction.status in RUNNING_STATUSES and extraction.mode == "live":
            await credits.release(session, org_id=org_id, charge=Charge.extraction(extraction.id, extraction.run))
            extraction.billed_pages = max(0, extraction.billed_pages - (extraction.page_count or 1))
        await service.tombstone(session, extraction, now)
        await _audit(session, "extraction.deleted", extraction, actor)
    return extraction


async def mark_purged(session: AsyncSession, extraction: Extraction, now: datetime) -> None:
    """Retention (§8.3): the files are gone; null the result data, keep the metadata and usage."""
    await session.execute(
        update(ExtractionResult)
        .where(ExtractionResult.extraction_id == extraction.id)
        .values(data=None, validation=None)
    )
    await purge_sample_tests(session, extraction.id, now)
    extraction.storage_key = None
    extraction.rendered_pages = 0
    extraction.search_text = search_text(extraction.file_name, None, None)
    extraction.purged_at = now
