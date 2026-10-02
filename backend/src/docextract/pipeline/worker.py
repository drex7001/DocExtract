"""`process_extraction`: the database side of the pipeline (ARCHITECTURE.md §12, Appendix C.1).

One job run:

1. **Slot** — one of the organization's N concurrency slots (N from its plan with billing), a session advisory
   lock held on a dedicated connection for the run (§12.4, D-015); none free → the job is re-deferred 15 s later.
2. **Claim** — `queued`, or `processing` whose claim is older than 15 minutes (a dead worker), becomes
   `processing` atomically; anything else is not ours (a duplicate job re-checks when the running
   claim would go stale).
3. **Process** — load the original, re-sniff, preprocess, store page images and text, classify
   (`auto`), extract/validate/escalate/decide (`pipeline/engine.py`). The whole run has a 10-minute
   deadline, well inside the 15-minute stale-claim window.
4. **Persist** — one transaction: results, status, `llm_calls`, `usage_daily`, field-correction
   baselines, credits commit (or release on failure), webhook deliveries (`extraction.<status>`).

Outcomes other than success:

- a document problem (encrypted, corrupt, unreadable, not a document, no usable model output) →
  `failed` with its code, credits released, no retry;
- every provider unavailable → back to `queued` and re-deferred with a growing delay (30 s … 15 min);
  after 24 h of unavailability → `failed` / `provider_unavailable` (D-015);
- an infrastructure error (database, storage) → back to `queued` and re-raised, so Procrastinate
  retries the job (3 runs in all); the last run fails the extraction with `extraction_failed`;
- cancellation (shutdown past the grace period) → back to `queued` with a fresh job.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.analytics import rollups
from docextract.billing.credits import Charge
from docextract.billing.entitlements import entitlements
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.extractions.models import Extraction, ExtractionResult
from docextract.extractions.sniff import SNIFF_BYTES, sniff
from docextract.extractions.wire import search_text
from docextract.llm.models import LlmCall
from docextract.llm.router import Budget, CallRecord
from docextract.logs import get_logger
from docextract.observability import metrics
from docextract.observability.tracing import tracer
from docextract.orgs.models import Organization
from docextract.pipeline import engine
from docextract.pipeline.preprocess import Prepared, PreprocessError, preprocess
from docextract.pipeline.prompting import PROMPT_VERSION, Candidate, classification_candidate
from docextract.queue.jobqueue import JobSpec
from docextract.queue.resources import WorkerResources
from docextract.storage.base import BlobNotFoundError, BlobStore
from docextract.storage.keys import extraction_prefix, page_image_key, page_text_key
from docextract.templates.service import (
    AUTO,
    ResolvedTemplate,
    default_template_key,
    list_templates,
    resolve_template,
    version_by_id,
)
from docextract.webhooks import service as webhooks

log = get_logger("docextract.pipeline")

TASK_NAME = "pipeline.process_extraction"
STALE_CLAIM = timedelta(minutes=15)
DEADLINE_S = 600.0
CONCURRENCY_RETRY = timedelta(seconds=15)
UNAVAILABLE_MIN_DELAY = timedelta(seconds=30)
UNAVAILABLE_MAX_DELAY = timedelta(minutes=15)
UNAVAILABLE_GIVE_UP = timedelta(hours=24)


class PipelineFailure(Exception):
    """A deterministic failure of this document: persisted as `failed` with `code`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Run:
    """What one run learned, for persistence."""

    org_id: uuid.UUID
    extraction_id: uuid.UUID
    started: float = field(default_factory=time.monotonic)
    prepared: Prepared | None = None
    rendered_pages: int = 0
    calls: list[CallRecord] = field(default_factory=list)
    classification: dict[str, Any] | None = None
    template: ResolvedTemplate | None = None
    # Where the document's files live: the platform store or the organization's own bucket (M10).
    store: BlobStore | None = None


def _job(org_id: uuid.UUID, extraction_id: uuid.UUID, scheduled_at: datetime | None = None) -> JobSpec:
    from docextract.queue.app import QUEUE_EXTRACT

    return JobSpec(
        task_name=TASK_NAME,
        queue=QUEUE_EXTRACT,
        args={"org_id": str(org_id), "extraction_id": str(extraction_id)},
        scheduled_at=scheduled_at,
    )


async def defer_later(res: WorkerResources, org_id: uuid.UUID, extraction_id: uuid.UUID, at: datetime) -> None:
    async with tenant_session(res.db, org_id) as session:
        await res.job_queue.defer_in_tx(session, _job(org_id, extraction_id, at))


# ---- 1. per-organization concurrency slots -----------------------------------------------------------


@asynccontextmanager
async def org_slot(db: Database, org_id: uuid.UUID, limit: int) -> AsyncIterator[int | None]:
    """Hold one of the org's `limit` slots (session advisory locks on a dedicated autocommit
    connection) for the duration; yields the slot number, or None when all are taken."""
    async with db.engine.connect() as connection:
        await connection.execution_options(isolation_level="AUTOCOMMIT")
        slot: int | None = None
        for index in range(limit):
            acquired: bool = (
                await connection.execute(
                    text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"),
                    {"key": f"dx-org-slot:{org_id}:{index}"},
                )
            ).scalar_one()
            if acquired:
                slot = index
                break
        try:
            yield slot
        finally:
            if slot is not None:
                try:
                    await asyncio.shield(
                        connection.execute(
                            text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"),
                            {"key": f"dx-org-slot:{org_id}:{slot}"},
                        )
                    )
                except BaseException:
                    # Never return a connection that may still hold the lock to the pool.
                    await connection.invalidate()
                    raise


async def org_concurrency(res: WorkerResources, org_id: uuid.UUID) -> int:
    """The organization's slot count: its plan's `concurrency` with billing (Free 2 … Scale 25, §12.4), else
    `DOCEXTRACT_PIPELINE_ORG_CONCURRENCY`."""
    if not res.settings.billing_enabled:
        return res.settings.pipeline_org_concurrency
    async with tenant_session(res.db, org_id) as session:
        ent = await entitlements(session, res.settings, org_id)
    return ent.concurrency(res.settings.pipeline_org_concurrency)


# ---- 2. claim ----------------------------------------------------------------------------------------


async def claim(db: Database, org_id: uuid.UUID, extraction_id: uuid.UUID, now: datetime) -> Extraction | None:
    """The idempotent claim of §12.1; None when the extraction isn't ours to process."""
    async with tenant_session(db, org_id) as session:
        claimed = (
            await session.execute(
                update(Extraction)
                .where(
                    Extraction.id == extraction_id,
                    Extraction.deleted_at.is_(None),
                    (Extraction.status == "queued")
                    | ((Extraction.status == "processing") & (Extraction.started_at < now - STALE_CLAIM)),
                )
                .values(status="processing", started_at=now, attempts=Extraction.attempts + 1)
                .returning(Extraction)
            )
        ).scalar_one_or_none()
        return claimed


async def _not_claimed(res: WorkerResources, org_id: uuid.UUID, extraction_id: uuid.UUID) -> None:
    async with tenant_session(res.db, org_id) as session:
        row = (
            await session.execute(
                select(Extraction.status, Extraction.started_at, Extraction.deleted_at).where(
                    Extraction.id == extraction_id
                )
            )
        ).one_or_none()
    if row is None or row.deleted_at is not None or row.status != "processing" or row.started_at is None:
        log.info("extraction_not_claimable", extraction_id=str(extraction_id), status=row.status if row else None)
        return
    # Another run holds a fresh claim (a duplicate or retried job). Look again once that claim would be
    # stale, so a worker that died mid-run can't strand the extraction.
    metrics.EXTRACTIONS_DEFERRED.labels("busy").inc()
    await defer_later(res, org_id, extraction_id, row.started_at + STALE_CLAIM + timedelta(seconds=10))


# ---- the run -----------------------------------------------------------------------------------------


async def process_extraction(
    res: WorkerResources, org_id: uuid.UUID, extraction_id: uuid.UUID, *, final_attempt: bool = True
) -> None:
    async with org_slot(res.db, org_id, await org_concurrency(res, org_id)) as slot:
        if slot is None:
            metrics.EXTRACTIONS_DEFERRED.labels("concurrency").inc()
            await defer_later(res, org_id, extraction_id, clock.utcnow() + CONCURRENCY_RETRY)
            return
        extraction = await claim(res.db, org_id, extraction_id, clock.utcnow())
        if extraction is None:
            await _not_claimed(res, org_id, extraction_id)
            return
        run = Run(org_id, extraction_id)
        with tracer.start_as_current_span(
            "pipeline.process_extraction", attributes={"docextract.extraction_id": str(extraction_id)}
        ):
            try:
                async with asyncio.timeout(DEADLINE_S):
                    await _process(res, extraction, run)
            except PipelineFailure as failure:
                await _finish_failed(res, run, failure.code, failure.message)
            except TimeoutError:
                log.warning("pipeline_deadline", extraction_id=str(extraction_id), seconds=DEADLINE_S)
                await _unavailable(res, extraction, run, f"the pipeline did not finish within {DEADLINE_S:.0f} s")
            except asyncio.CancelledError:
                await asyncio.shield(_requeue(res, run, redefer=True))
                raise
            except Exception:
                if final_attempt:
                    log.exception("pipeline_failed_permanently", extraction_id=str(extraction_id))
                    await _finish_failed(res, run, "extraction_failed", "An internal error stopped processing.")
                    return
                log.exception("pipeline_error_will_retry", extraction_id=str(extraction_id))
                await _requeue(res, run, redefer=False)
                raise
        metrics.PIPELINE_DURATION.observe(time.monotonic() - run.started)


async def _process(res: WorkerResources, extraction: Extraction, run: Run) -> None:
    if extraction.storage_key is None:
        raise PipelineFailure("extraction_failed", "The uploaded file is no longer stored.")
    async with tenant_session(res.db, run.org_id) as session:
        run.store = await res.stores.get(session, extraction.storage_config_id)
    try:
        document = await run.store.get_bytes(extraction.storage_key)
    except BlobNotFoundError:
        raise PipelineFailure("extraction_failed", "The uploaded file is missing from storage.") from None
    kind = sniff(document[:SNIFF_BYTES])
    if kind is None:
        raise PipelineFailure("image_unreadable", "The file is not a supported document type.")
    with tracer.start_as_current_span("pipeline.preprocess"):
        try:
            run.prepared = await preprocess(document, kind.mime)
        except PreprocessError as exc:
            raise PipelineFailure(exc.code, exc.message) from None
    metrics.PAGES.labels(run.prepared.route).inc(run.prepared.page_count)
    await _store_pages(run.store, run.org_id, run.extraction_id, run.prepared)
    run.rendered_pages = run.prepared.page_count

    async with tenant_session(res.db, run.org_id) as session:
        org_settings = (
            await session.execute(select(Organization.settings).where(Organization.id == run.org_id))
        ).scalar_one_or_none()
        options = engine.ProcessingOptions.from_settings(org_settings)
        # The organization's own LLM keys, when it brings some (M10).
        router = await res.byo_llm.router(session, run.org_id, await entitlements(session, res.settings, run.org_id))
        if extraction.template_version_id is not None:
            run.template = await version_by_id(session, extraction.template_version_id)
            candidates: list[Candidate] = []
            default_key = AUTO
        else:
            candidates = [
                classification_candidate(template)
                for template in await list_templates(session)
                if options.classifies(template.key)
            ]
            default_key = await default_template_key(session, run.org_id)
    # The cost cap applies per run (retries of a run share it; a user re-run starts afresh).
    budget = Budget(res.llm.config.policy.per_document_cost_cap_usd, spent=extraction.run_llm_cost_usd)
    sha = extraction.file_sha256
    route: Literal["extract", "escalate"] = "extract"
    if extraction.llm_route == "escalate":
        if router.has_route("escalate"):
            route = "escalate"
        else:
            log.warning("escalate_route_missing", extraction_id=str(run.extraction_id))

    if run.template is None:
        with tracer.start_as_current_span("pipeline.classify"):
            outcome = await engine.classify(router, run.prepared, candidates, budget, document_sha256=sha)
        run.calls.extend(outcome.calls)
        if outcome.unavailable:
            await _unavailable(res, extraction, run, outcome.detail or "classification route unavailable")
            return
        run.classification = outcome.as_json()
        key = outcome.template_key
        if key is None:
            if options.classify_fallback == "not_a_document" or default_key == AUTO:
                raise PipelineFailure("not_a_document", "The document matches none of the organization's templates.")
            key = default_key
        async with tenant_session(res.db, run.org_id) as session:
            run.template = await resolve_template(session, key)
        if run.template is None:
            raise PipelineFailure("extraction_failed", f"The template {key!r} is not available.")
    template = engine.TemplateInput(
        run.template.key, run.template.parsed(), run.template.compiled_schema, run.template.version_id
    )
    with tracer.start_as_current_span("pipeline.extract"):
        result = await engine.extract(router, run.prepared, template, options, budget, document_sha256=sha, route=route)
    run.calls.extend(result.calls)
    if result.status == "unavailable":
        await _unavailable(res, extraction, run, result.failure_message or "extract route unavailable")
        return
    if result.status == "failed":
        raise PipelineFailure(result.failure_code or "extraction_failed", result.failure_message or "")
    await _finish(res, run, result)


async def _one_chunk(data: bytes) -> AsyncIterator[bytes]:
    yield data


async def _store_pages(store: BlobStore, org_id: uuid.UUID, extraction_id: uuid.UUID, prepared: Prepared) -> None:
    for page in prepared.pages:
        await store.put_stream(page_image_key(org_id, extraction_id, page.number), _one_chunk(page.image), "image/jpeg")
        if page.text:
            await store.put_stream(
                page_text_key(org_id, extraction_id, page.number),
                _one_chunk(page.text.encode()),
                "text/plain; charset=utf-8",
            )


# ---- 4. persist --------------------------------------------------------------------------------------


def _call_rows(run: Run) -> list[LlmCall]:
    return call_rows(run.org_id, run.extraction_id, run.calls)


def call_rows(
    org_id: uuid.UUID, extraction_id: uuid.UUID, calls: list[CallRecord], *, template_test_id: uuid.UUID | None = None
) -> list[LlmCall]:
    """One `llm_calls` row per attempt (§10)."""
    return [
        LlmCall(
            organization_id=org_id,
            extraction_id=extraction_id,
            template_test_id=template_test_id,
            purpose=call.purpose,
            provider=call.provider,
            model=call.model,
            attempt=call.attempt,
            fallback_depth=call.fallback_depth,
            status=call.status,
            error_class=call.error_class,
            input_tokens=call.usage.input_tokens,
            output_tokens=call.usage.output_tokens,
            reasoning_tokens=call.usage.reasoning_tokens,
            cached_tokens=call.usage.cached_tokens,
            latency_ms=call.latency_ms,
            cost_usd=call.cost_usd,
            prompt_version=PROMPT_VERSION,
            created_at=call.created_at,
            byo=call.byo,
        )
        for call in calls
    ]


def _duration_s(extraction: Extraction, now: datetime) -> float | None:
    """Queued (upload or re-run) → finished: what the customer waited, for the p50/p95 on the overview."""
    return (now - extraction.queued_at).total_seconds() if extraction.queued_at else None


def _cost(run: Run) -> Decimal:
    return sum((call.cost_usd for call in run.calls), Decimal(0))


def _byo_cost(run: Run) -> Decimal:
    """The part paid with the organization's own keys (M10)."""
    return sum((call.cost_usd for call in run.calls if call.byo), Decimal(0))


async def _lock_live(session: AsyncSession, run: Run) -> Extraction | None:
    """The extraction, row-locked, if it is still this run's to finish (not deleted meanwhile)."""
    extraction = (
        await session.execute(select(Extraction).where(Extraction.id == run.extraction_id).with_for_update())
    ).scalar_one_or_none()
    if extraction is None or extraction.deleted_at is not None or extraction.status != "processing":
        return None
    return extraction


async def _purge_if_deleted(res: WorkerResources, run: Run) -> None:
    """Deleted while processing: the DELETE purged the folder before this run wrote pages."""
    log.info("extraction_deleted_during_processing", extraction_id=str(run.extraction_id))
    await (run.store or res.blob_store).delete_prefix(extraction_prefix(run.org_id, run.extraction_id))


async def _finish(res: WorkerResources, run: Run, result: engine.ExtractOutcome) -> None:
    assert run.template is not None
    assert run.prepared is not None
    assert result.data is not None
    assert result.report is not None
    now = clock.utcnow()
    cost = _cost(run)
    async with tenant_session(res.db, run.org_id) as session:
        extraction = await _lock_live(session, run)
        if extraction is None:
            deleted = True
        else:
            deleted = False
            session.add_all(_call_rows(run))
            common = {
                "provider": result.provider,
                "model": result.model,
                "fallback_depth": result.fallback_depth,
                "run": extraction.run,
            }
            session.add(
                ExtractionResult(
                    organization_id=run.org_id,
                    extraction_id=run.extraction_id,
                    kind="raw",
                    data=result.raw,
                    created_at=now,
                    **common,
                )
            )
            session.add(
                ExtractionResult(
                    organization_id=run.org_id,
                    extraction_id=run.extraction_id,
                    kind="validated",
                    data=result.data,
                    validation=result.report.as_json(),
                    created_at=now,
                    **common,
                )
            )
            pages = run.prepared.page_count
            reserved = extraction.page_count or 1  # what the upload (or re-run) reserved
            extraction.status = result.status
            extraction.review_reasons = result.reasons
            extraction.completed_at = now
            extraction.input_route = run.prepared.route
            extraction.page_count = pages
            extraction.rendered_pages = run.rendered_pages
            extraction.template_key = run.template.key
            extraction.template_version_id = run.template.version_id
            extraction.classification = run.classification
            extraction.llm_cost_usd += cost
            extraction.run_llm_cost_usd += cost
            extraction.unavailable_since = None
            extraction.failure_code = None
            extraction.failure_message = None
            extraction.search_text = search_text(extraction.file_name, run.template.parsed(), result.data)
            if extraction.mode == "live":
                extraction.billed_pages += pages - reserved  # settles the reservation; earlier runs stay billed
                await res.credits.commit(
                    session, org_id=run.org_id, charge=Charge.extraction(run.extraction_id, extraction.run), pages=pages
                )
            await rollups.record_usage(
                session,
                org_id=run.org_id,
                day=now.date(),
                status=result.status,
                pages=pages,
                llm_cost_usd=cost,
                byo_llm_cost_usd=_byo_cost(run),
                fallback_calls=sum(call.fallback_depth > 0 for call in run.calls),
                origin=rollups.Origin(extraction.source, extraction.api_key_id, run.template.key),
                duration_s=_duration_s(extraction, now),
            )
            await rollups.record_extracted_fields(
                session,
                org_id=run.org_id,
                template_version_id=run.template.version_id,
                day=now.date(),
                paths=rollups.field_paths(run.template.parsed()),
            )
            await webhooks.enqueue_extraction_event(
                session, res.job_queue, extraction=extraction, event=f"extraction.{result.status}", now=now
            )
    if deleted:
        await _purge_if_deleted(res, run)
        return
    metrics.EXTRACTIONS.labels(result.status, "").inc()
    log.info(
        "extraction_finished",
        extraction_id=str(run.extraction_id),
        status=result.status,
        reasons=result.reasons,
        provider=result.provider,
        model=result.model,
        fallback_depth=result.fallback_depth,
        escalated=result.escalated,
        cost_usd=str(cost),
    )


async def _finish_failed(res: WorkerResources, run: Run, code: str, message: str) -> None:
    now = clock.utcnow()
    cost = _cost(run)
    async with tenant_session(res.db, run.org_id) as session:
        extraction = await _lock_live(session, run)
        if extraction is None:
            deleted = True
        else:
            deleted = False
            session.add_all(_call_rows(run))
            extraction.status = "failed"
            extraction.failure_code = code
            extraction.failure_message = message
            extraction.review_reasons = []
            extraction.completed_at = now
            extraction.rendered_pages = run.rendered_pages
            if extraction.mode == "live":  # failures are never charged (§14.4); earlier runs stay billed
                extraction.billed_pages = max(0, extraction.billed_pages - (extraction.page_count or 1))
            if run.prepared is not None:
                extraction.page_count = run.prepared.page_count
                extraction.input_route = run.prepared.route
            if run.classification is not None:
                extraction.classification = run.classification
            extraction.llm_cost_usd += cost
            extraction.run_llm_cost_usd += cost
            await res.credits.release(
                session, org_id=run.org_id, charge=Charge.extraction(run.extraction_id, extraction.run)
            )
            await rollups.record_usage(
                session,
                org_id=run.org_id,
                day=now.date(),
                status="failed",
                pages=extraction.page_count or 0,
                llm_cost_usd=cost,
                byo_llm_cost_usd=_byo_cost(run),
                fallback_calls=sum(call.fallback_depth > 0 for call in run.calls),
                origin=rollups.Origin(
                    extraction.source,
                    extraction.api_key_id,
                    run.template.key if run.template else extraction.template_key,
                ),
                duration_s=_duration_s(extraction, now),
            )
            await webhooks.enqueue_extraction_event(
                session, res.job_queue, extraction=extraction, event="extraction.failed", now=now
            )
    if deleted:
        await _purge_if_deleted(res, run)
        return
    metrics.EXTRACTIONS.labels("failed", code).inc()
    log.info("extraction_failed", extraction_id=str(run.extraction_id), failure_code=code, message=message)


async def _unavailable(res: WorkerResources, extraction: Extraction, run: Run, detail: str) -> None:
    """Every provider was unavailable: wait and try again (no retry consumed), give up after 24 h."""
    now = clock.utcnow()
    since = extraction.unavailable_since or now
    if now - since >= UNAVAILABLE_GIVE_UP:
        await _finish_failed(
            res,
            run,
            "provider_unavailable",
            "No LLM provider was available for 24 hours; the extraction was not processed.",
        )
        return
    delay = min(max(UNAVAILABLE_MIN_DELAY, now - since), UNAVAILABLE_MAX_DELAY)
    async with tenant_session(res.db, run.org_id) as session:
        row = await _lock_live(session, run)
        if row is None:
            return
        session.add_all(_call_rows(run))
        row.status = "queued"
        row.started_at = None
        row.unavailable_since = since
        row.llm_cost_usd += _cost(run)
        row.run_llm_cost_usd += _cost(run)
        await res.job_queue.defer_in_tx(session, _job(run.org_id, run.extraction_id, now + delay))
    metrics.EXTRACTIONS_DEFERRED.labels("unavailable").inc()
    log.warning(
        "extraction_waiting_for_provider",
        extraction_id=str(run.extraction_id),
        retry_in_s=int(delay.total_seconds()),
        unavailable_since=since.isoformat(),
        detail=detail[:500],
    )


async def _requeue(res: WorkerResources, run: Run, *, redefer: bool) -> None:
    """Back to `queued`: before a Procrastinate retry (`redefer=False`) or with a new job (cancelled)."""
    try:
        async with tenant_session(res.db, run.org_id) as session:
            row = await _lock_live(session, run)
            if row is None:
                return
            session.add_all(_call_rows(run))
            row.status = "queued"
            row.started_at = None
            row.llm_cost_usd += _cost(run)
            row.run_llm_cost_usd += _cost(run)
            if redefer:
                await res.job_queue.defer_in_tx(session, _job(run.org_id, run.extraction_id))
    except Exception:  # the stale-claim rule still recovers the extraction
        log.exception("extraction_requeue_failed", extraction_id=str(run.extraction_id))
