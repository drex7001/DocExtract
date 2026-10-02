"""Test on sample (Appendix D → Templates; D-035): the builder's draft run on one of the organization's
documents, so a template can be tried before it is published.

`start` checks the definition and the sample, reserves the sample's pages (a test run is charged like a
re-run, §14.4) and enqueues `templates.run_test` in the same transaction. The task processes the sample's
original exactly like the pipeline does — preprocess, then the engine's extract → validate → escalate
under the organization's processing settings — but stores the outcome on the `template_tests` row only:
the document, its results, its activity and its webhooks are untouched. The LLM calls are recorded
against the test (`llm_calls.template_test_id`); pages and cost count in `usage_daily` (not as a
document). A failure releases the pages. Provider outages fail the test at once (`provider_unavailable`)
instead of waiting like an extraction does: someone is watching the builder.

Test data (the definition that ran and the result) is nulled after 24 h by a maintenance task, and at
once when the sample document is deleted or purged by retention (`service.purge_sample_tests`).
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.analytics import rollups
from docextract.billing.credits import Charge, Credits, InsufficientCreditsError
from docextract.billing.entitlements import entitlements
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.errors import APIError
from docextract.extractions.models import Extraction
from docextract.extractions.sniff import SNIFF_BYTES, sniff
from docextract.ids import uuid7
from docextract.llm.router import Budget, CallRecord
from docextract.logs import get_logger
from docextract.orgs.models import Organization
from docextract.pipeline import engine
from docextract.pipeline import worker as pipeline
from docextract.pipeline.preprocess import Prepared, PreprocessError, preprocess
from docextract.queue.jobqueue import JobQueue, JobSpec
from docextract.queue.resources import WorkerResources
from docextract.storage.base import BlobNotFoundError
from docextract.templates.builtins import canonical_definition
from docextract.templates.compiler import compile_schema
from docextract.templates.definition import TemplateDefinition
from docextract.templates.models import Template, TemplateTest

log = get_logger("docextract.templates.testing")

TASK_NAME = "templates.run_test"
DATA_RETENTION = timedelta(hours=24)
RUNNING = ("queued", "processing")
STALE_CLAIM = pipeline.STALE_CLAIM


class RunFailure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def job(org_id: uuid.UUID, test_id: uuid.UUID, scheduled_at: datetime | None = None) -> JobSpec:
    from docextract.queue.app import QUEUE_EXTRACT

    return JobSpec(
        task_name=TASK_NAME,
        queue=QUEUE_EXTRACT,
        args={"org_id": str(org_id), "test_id": str(test_id)},
        scheduled_at=scheduled_at,
    )


async def start(
    session: AsyncSession,
    job_queue: JobQueue,
    credits: Credits,
    *,
    template: Template,
    definition: TemplateDefinition,
    sample: Extraction,
    user_id: uuid.UUID,
    now: datetime,
) -> TemplateTest:
    """Queue a test run of `definition` on `sample` (both already checked to belong to the org)."""
    if sample.storage_key is None or sample.purged_at is not None:
        raise APIError(400, "invalid_request", "The original file of that document is no longer stored.")
    test_id = uuid7()
    pages = sample.page_count or 1
    test = TemplateTest(
        id=test_id,
        organization_id=sample.organization_id,
        template_id=template.id,
        extraction_id=sample.id,
        created_by=user_id,
        status="queued",
        definition=canonical_definition(definition),
        compiled_schema=compile_schema(definition),
        pages=pages,
        billed_pages=pages,  # the reservation shows as used until the run settles it
        created_at=now,
    )
    session.add(test)
    await session.flush()
    try:  # keyed by the test run, not the sample's own runs (D-036)
        await credits.reserve(
            session, org_id=sample.organization_id, charge=Charge.template_test(sample.id, test_id), pages=pages
        )
    except InsufficientCreditsError as exc:
        raise APIError(
            402,
            "insufficient_credits",
            "Not enough page credits to test the template on this document.",
            pages_required=exc.pages_required,
            pages_remaining=exc.pages_remaining,
        ) from None
    await job_queue.defer_in_tx(session, job(sample.organization_id, test_id))
    return test


# ---- the task ----------------------------------------------------------------------------------------


@dataclass
class _Run:
    org_id: uuid.UUID
    test_id: uuid.UUID
    extraction_id: uuid.UUID
    calls: list[CallRecord] = field(default_factory=list)
    prepared: Prepared | None = None

    @property
    def cost(self) -> Decimal:
        return sum((call.cost_usd for call in self.calls), Decimal(0))

    @property
    def byo_cost(self) -> Decimal:
        return sum((call.cost_usd for call in self.calls if call.byo), Decimal(0))


async def _claim(res: WorkerResources, org_id: uuid.UUID, test_id: uuid.UUID, now: datetime) -> TemplateTest | None:
    async with tenant_session(res.db, org_id) as session:
        claimed = (
            await session.execute(
                update(TemplateTest)
                .where(
                    TemplateTest.id == test_id,
                    (TemplateTest.status == "queued")
                    | ((TemplateTest.status == "processing") & (TemplateTest.started_at < now - STALE_CLAIM)),
                )
                .values(status="processing", started_at=now)
                .returning(TemplateTest)
            )
        ).scalar_one_or_none()
        return claimed


async def run_test(res: WorkerResources, org_id: uuid.UUID, test_id: uuid.UUID) -> None:
    """`templates.run_test`: shares the organization's pipeline slots (§12.4)."""
    async with pipeline.org_slot(res.db, org_id, await pipeline.org_concurrency(res, org_id)) as slot:
        if slot is None:
            async with tenant_session(res.db, org_id) as session:
                await res.job_queue.defer_in_tx(
                    session, job(org_id, test_id, clock.utcnow() + pipeline.CONCURRENCY_RETRY)
                )
            return
        test = await _claim(res, org_id, test_id, clock.utcnow())
        if test is None:
            log.info("template_test_not_claimable", test_id=str(test_id))
            return
        run = _Run(org_id, test_id, test.extraction_id)
        try:
            async with asyncio.timeout(pipeline.DEADLINE_S):
                outcome = await _process(res, test, run)
            await _finish(res, run, outcome)
        except RunFailure as failure:
            await _finish_failed(res, run, failure.code, failure.message)
        except TimeoutError:
            await _finish_failed(
                res, run, "extraction_failed", f"The test did not finish within {pipeline.DEADLINE_S:.0f} s."
            )
        except Exception:
            log.exception("template_test_error", test_id=str(test_id))
            await asyncio.shield(_finish_failed(res, run, "extraction_failed", "An internal error stopped the test."))


async def _process(res: WorkerResources, test: TemplateTest, run: _Run) -> engine.ExtractOutcome:
    if test.definition is None or test.compiled_schema is None:
        raise RunFailure("extraction_failed", "The test's template definition is no longer stored.")
    async with tenant_session(res.db, run.org_id) as session:
        sample = await session.get(Extraction, test.extraction_id)
        key = (await session.execute(select(Template.key).where(Template.id == test.template_id))).scalar_one()
        org_settings = (
            await session.execute(select(Organization.settings).where(Organization.id == run.org_id))
        ).scalar_one_or_none()
        if sample is None or sample.deleted_at is not None or sample.storage_key is None:
            raise RunFailure("extraction_failed", "The sample document is no longer stored.")
        store = await res.stores.get(session, sample.storage_config_id)
        router = await res.byo_llm.router(session, run.org_id, await entitlements(session, res.settings, run.org_id))
    try:
        document = await store.get_bytes(sample.storage_key)
    except BlobNotFoundError:
        raise RunFailure("extraction_failed", "The sample document is missing from storage.") from None
    kind = sniff(document[:SNIFF_BYTES])
    if kind is None:
        raise RunFailure("image_unreadable", "The sample is not a supported document type.")
    try:
        run.prepared = await preprocess(document, kind.mime)
    except PreprocessError as exc:
        raise RunFailure(exc.code, exc.message) from None
    definition = TemplateDefinition.model_validate(test.definition)
    options = engine.ProcessingOptions.from_settings(org_settings)
    budget = Budget(res.llm.config.policy.per_document_cost_cap_usd)
    outcome = await engine.extract(
        router,
        run.prepared,
        engine.TemplateInput(key, definition, test.compiled_schema),
        options,
        budget,
        document_sha256=sample.file_sha256,
    )
    run.calls.extend(outcome.calls)
    if outcome.status == "unavailable":
        raise RunFailure("provider_unavailable", "No LLM provider is available right now. Try again later.")
    if outcome.status == "failed":
        raise RunFailure(outcome.failure_code or "extraction_failed", outcome.failure_message or "")
    return outcome


async def _lock(session: AsyncSession, test_id: uuid.UUID) -> TemplateTest | None:
    test = (
        await session.execute(select(TemplateTest).where(TemplateTest.id == test_id).with_for_update())
    ).scalar_one_or_none()
    return test if test is not None and test.status == "processing" else None


async def _finish(res: WorkerResources, run: _Run, outcome: engine.ExtractOutcome) -> None:
    assert run.prepared is not None
    assert outcome.data is not None
    assert outcome.report is not None
    now = clock.utcnow()
    async with tenant_session(res.db, run.org_id) as session:
        test = await _lock(session, run.test_id)
        if test is None:
            return
        session.add_all(pipeline.call_rows(run.org_id, run.extraction_id, run.calls, template_test_id=run.test_id))
        pages = run.prepared.page_count
        test.status = outcome.status
        test.data = outcome.data
        test.validation = outcome.report.as_json()
        test.review_reasons = outcome.reasons
        test.provider = outcome.provider
        test.model = outcome.model
        test.fallback_depth = outcome.fallback_depth
        test.escalated = outcome.escalated
        test.input_route = run.prepared.route
        test.billed_pages += pages - test.pages  # settles the reservation
        test.pages = pages
        test.llm_cost_usd = run.cost
        test.finished_at = now
        await res.credits.commit(
            session, org_id=run.org_id, charge=Charge.template_test(run.extraction_id, run.test_id), pages=pages
        )
        await rollups.record_usage(
            session,
            org_id=run.org_id,
            day=now.date(),
            status=outcome.status,
            pages=pages,
            llm_cost_usd=run.cost,
            byo_llm_cost_usd=run.byo_cost,
            fallback_calls=sum(call.fallback_depth > 0 for call in run.calls),
            document=False,
            origin=rollups.Origin("template_test", None, await _template_key(session, test)),
        )
    log.info(
        "template_test_finished",
        test_id=str(run.test_id),
        status=outcome.status,
        provider=outcome.provider,
        model=outcome.model,
        cost_usd=str(run.cost),
    )


async def _finish_failed(res: WorkerResources, run: _Run, code: str, message: str) -> None:
    now = clock.utcnow()
    async with tenant_session(res.db, run.org_id) as session:
        test = await _lock(session, run.test_id)
        if test is None:
            return
        session.add_all(pipeline.call_rows(run.org_id, run.extraction_id, run.calls, template_test_id=run.test_id))
        test.status = "failed"
        test.failure_code = code
        test.failure_message = message
        test.billed_pages = 0  # failures are never charged (§14.4)
        test.llm_cost_usd = run.cost
        test.finished_at = now
        if run.prepared is not None:
            test.pages = run.prepared.page_count
            test.input_route = run.prepared.route
        await res.credits.release(
            session, org_id=run.org_id, charge=Charge.template_test(run.extraction_id, run.test_id)
        )
        await rollups.record_usage(
            session,
            org_id=run.org_id,
            day=now.date(),
            status="failed",
            pages=0,
            llm_cost_usd=run.cost,
            byo_llm_cost_usd=run.byo_cost,
            fallback_calls=sum(call.fallback_depth > 0 for call in run.calls),
            document=False,
            origin=rollups.Origin("template_test", None, await _template_key(session, test)),
        )
    log.info("template_test_failed", test_id=str(run.test_id), failure_code=code, message=message)


ABANDONED_AFTER = timedelta(hours=2)


async def fail_abandoned(db: Database, credits: Credits, now: datetime) -> int:
    """Runs still unfinished two hours after they were queued (their worker died past every retry) fail
    uncharged: their reservation is released. Listed across organizations by a SECURITY DEFINER function (ids
    only, migration 0008), each failed in its own tenant transaction."""
    async with db.sessionmaker() as session, session.begin():
        rows = (
            await session.execute(
                text("SELECT organization_id, test_id FROM abandoned_template_tests(:before)"),
                {"before": now - ABANDONED_AFTER},
            )
        ).all()
    failed = 0
    for org_id, test_id in rows:
        async with tenant_session(db, org_id) as session:
            test = (
                await session.execute(select(TemplateTest).where(TemplateTest.id == test_id).with_for_update())
            ).scalar_one_or_none()
            if test is None or test.status not in RUNNING:
                continue
            test.status = "failed"
            test.failure_code = "extraction_failed"
            test.failure_message = "The test did not finish."
            test.billed_pages = 0
            test.finished_at = now
            await credits.release(session, org_id=org_id, charge=Charge.template_test(test.extraction_id, test.id))
            failed += 1
    if failed:
        log.warning("template_tests_abandoned", count=failed)
    return failed


async def _template_key(session: AsyncSession, test: TemplateTest) -> str:
    template = await session.get(Template, test.template_id)
    return template.key if template is not None else ""


async def purge_old(session: AsyncSession, now: datetime) -> int:
    """Null the data of finished test runs older than 24 h (SECURITY DEFINER, migrations 0007/0008)."""
    purged: int = (
        await session.execute(
            text("SELECT purge_template_test_data(:before, :now)"), {"before": now - DATA_RETENTION, "now": now}
        )
    ).scalar_one()
    return purged
