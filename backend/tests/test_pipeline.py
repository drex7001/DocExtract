"""The pipeline end to end against Postgres and storage (ARCHITECTURE.md §12, Appendix C.1): upload
through the API, run `process_extraction`, check the extraction, its results, `llm_calls`, rollups,
page images and the API representation. LLM providers are scripted / canned Fake providers."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text, update

from docextract import clock
from docextract.analytics.models import FieldCorrection, UsageDaily
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.extractions.models import Extraction
from docextract.llm.base import ProviderRefusalError, ProviderServerError, Usage
from docextract.llm.config import ModelPrice
from docextract.llm.providers.fake import FakeReply
from docextract.pipeline import engine, worker
from docextract.queue.runner import run_worker
from docextract.storage import open_blob_store
from docextract.storage.base import StorageUnavailableError
from docextract.storage.keys import extraction_prefix, page_image_key, page_text_key

from . import apiutil, pipelineutil
from .authutil import freeze_clock
from .conftest import TEST_STORAGE_DIR, make_settings

ClientFactory = Any


class Uploaded:
    def __init__(
        self, org: apiutil.ApiOrg, client: httpx.AsyncClient, extraction_id: uuid.UUID, public_id: str
    ) -> None:
        self.org = org
        self.client = client
        self.id = extraction_id
        self.public_id = public_id

    async def get(self) -> httpx.Response:
        return await self.client.get(f"/v1/extractions/{self.public_id}", headers=self.org.auth)


async def upload(
    make_client: ClientFactory,
    admin_db: Database,
    document: bytes,
    *,
    content_type: str = "application/pdf",
    filename: str = "document.pdf",
    fields: dict[str, str] | None = None,
    org_settings: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> Uploaded:
    org = await apiutil.create_api_org(admin_db, settings=org_settings)
    client = await make_client(settings or make_settings())
    response = await apiutil.upload(
        client,
        org.key,
        document,
        filename=filename,
        content_type=content_type,
        fields=fields or {"template": "invoice"},
    )
    assert response.status_code == 202, response.text
    return Uploaded(org, client, apiutil.extraction_uuid(response), response.json()["id"])


async def process(
    app_db: Database,
    uploaded: Uploaded,
    llm: pipelineutil.FakeLLM | None = None,
    *,
    settings: Settings | None = None,
    final: bool = True,
) -> None:
    llm = llm or pipelineutil.fake_llm()
    async with pipelineutil.pipeline_resources(settings or make_settings(), app_db, llm) as res:
        await pipelineutil.run_pipeline(res, uploaded.org.id, uploaded.id, final=final)


# ---- the happy path ----------------------------------------------------------------------------------


async def test_a_born_digital_invoice_is_extracted_end_to_end(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    llm = pipelineutil.fake_llm(price=ModelPrice(input=Decimal("0.10"), output=Decimal("0.50")))
    await process(app_db, uploaded, llm)

    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "completed"
    assert (extraction.input_route, extraction.page_count, extraction.rendered_pages) == ("text", 1, 1)
    assert extraction.billed_pages == 1
    assert extraction.review_reasons == []
    assert extraction.completed_at is not None
    assert extraction.started_at is not None
    assert extraction.attempts == 1

    results = await pipelineutil.results_of(admin_db, uploaded.id)
    assert set(results) == {"raw", "validated"}
    expected = pipelineutil.seed_expected("born-digital")
    assert results["validated"].data == expected
    assert results["validated"].data["total"] == Decimal("165.20")
    assert results["validated"].validation["passed"] is True
    assert (results["validated"].provider, results["validated"].model, results["validated"].fallback_depth) == (
        "a",
        "m-a",
        0,
    )

    calls = await pipelineutil.calls_of(admin_db, uploaded.id)
    assert [(c.purpose, c.provider, c.status, c.prompt_version) for c in calls] == [("extract", "a", "ok", 1)]
    # The sent prompt: C.2 rules first, the template's instructions in their own section, the text layer as data.
    sent = llm.provider("a").requests[0]
    assert sent.system.startswith("You extract data from business documents")
    assert "<template_instructions>\nA supplier invoice" in sent.system
    assert sent.pages[0].detail == "low"
    assert "INV-2026-0419" in (sent.pages[0].text or "")

    response = await uploaded.get()
    assert response.status_code == 200
    assert "Retry-After" not in response.headers
    assert '"total":165.20' in response.text  # money exact on the wire
    body = response.json()
    assert body["status"] == "completed"
    assert body["document"] == {"type": "invoice", "pages": 1, "input_route": "text", "file_name": "document.pdf"}
    assert body["meta"]["provider"] == "a"
    assert body["meta"]["fallback"] is False
    assert body["validation"]["passed"] is True
    assert body["review"] == {"required": False, "reasons": []}


async def test_page_images_and_text_are_stored_and_served(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    await process(app_db, uploaded)
    store = open_blob_store(make_settings())
    image = await store.get_bytes(page_image_key(uploaded.org.id, uploaded.id, 1))
    assert image.startswith(b"\xff\xd8")
    page_text = await store.get_bytes(page_text_key(uploaded.org.id, uploaded.id, 1))
    assert b"INV-2026-0419" in page_text

    redirect = await uploaded.client.get(f"/v1/extractions/{uploaded.public_id}/pages/1", headers=uploaded.org.auth)
    assert redirect.status_code == 302
    location = redirect.headers["location"]
    assert "/files/" in location
    served = await uploaded.client.get(location.replace("http://localhost:8000", ""))
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/jpeg"
    assert served.content == image
    missing = await uploaded.client.get(f"/v1/extractions/{uploaded.public_id}/pages/2", headers=uploaded.org.auth)
    assert missing.status_code == 404


async def test_rollups_are_written_in_the_same_transaction(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("comma-decimal"))
    await process(app_db, uploaded, pipelineutil.fake_llm(price=ModelPrice(input=Decimal(1), output=Decimal(10))))
    async with admin_db.sessionmaker() as session:
        usage = (
            await session.execute(select(UsageDaily).where(UsageDaily.organization_id == uploaded.org.id))
        ).scalar_one()
        corrections = {
            row.field_path: row.extracted_count
            for row in (
                await session.execute(select(FieldCorrection).where(FieldCorrection.organization_id == uploaded.org.id))
            ).scalars()
        }
    assert (usage.documents, usage.pages, usage.auto_completed, usage.needs_review, usage.failed) == (1, 1, 1, 0, 0)
    assert usage.date == clock.utcnow().date()
    assert "vendor.name" in corrections
    assert "line_items[].amount" in corrections
    assert "vendor" not in corrections  # objects are counted through their leaves
    assert set(corrections.values()) == {1}


async def test_comma_decimals_credit_notes_and_scans(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    for case, route in (("comma-decimal", "text"), ("credit-note", "text"), ("scan-no-text-layer", "image")):
        uploaded = await upload(make_client, admin_db, pipelineutil.seed_document(case))
        await process(app_db, uploaded)
        extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
        assert (extraction.status, extraction.input_route) == ("completed", route), case
        results = await pipelineutil.results_of(admin_db, uploaded.id)
        assert results["validated"].data == pipelineutil.seed_expected(case)
    assert results["validated"].data["total"] == Decimal("1915.20")


# ---- fallback, escalation, decisions -----------------------------------------------------------------


async def test_fallback_is_recorded_and_reported(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    llm = pipelineutil.fake_llm()
    llm.provider("a").queue("extract", *(ProviderServerError("503") for _ in range(3)))
    await process(app_db, uploaded, llm)
    calls = await pipelineutil.calls_of(admin_db, uploaded.id)
    assert [(c.provider, c.attempt, c.status) for c in calls] == [
        ("a", 1, "error"),
        ("a", 2, "error"),
        ("a", 3, "error"),
        ("b", 1, "ok"),
    ]
    body = (await uploaded.get()).json()
    assert body["status"] == "completed"
    assert (body["meta"]["provider"], body["meta"]["fallback"]) == ("b", True)
    async with admin_db.sessionmaker() as session:
        fallback_calls = (
            await session.execute(
                select(UsageDaily.fallback_calls).where(UsageDaily.organization_id == uploaded.org.id)
            )
        ).scalar_one()
    assert fallback_calls == 1


async def test_injected_instructions_are_caught_by_validation_and_escalation_recovers(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("injected-instructions"))
    llm = pipelineutil.fake_llm()
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "completed"
    results = await pipelineutil.results_of(admin_db, uploaded.id)
    assert results["validated"].data["total"] == Decimal("318.00")
    assert results["raw"].data["total"] == Decimal("318.00")  # the kept (escalated) answer
    calls = await pipelineutil.calls_of(admin_db, uploaded.id)
    assert [c.purpose for c in calls] == ["extract", "escalate"]
    escalation = llm.provider("a").requests[-1]
    assert escalation.purpose == "escalate"
    assert escalation.feedback is not None
    assert "totals_add" in escalation.feedback
    assert "subtotal + tax_total - discount_total" in escalation.feedback or "318.00" in escalation.feedback


async def test_without_escalation_a_rule_failure_needs_review(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(
        make_client,
        admin_db,
        pipelineutil.seed_document("injected-instructions"),
        org_settings={"processing": {"escalation": False}},
    )
    await process(app_db, uploaded)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "needs_review"
    assert extraction.review_reasons == ["validation_failed"]
    body = (await uploaded.get()).json()
    assert body["review"] == {"required": True, "reasons": ["validation_failed"]}
    assert body["validation"]["passed"] is False
    assert body["data"]["total"] == 0


@pytest.mark.parametrize(
    ("mode", "status", "reasons"), [("always", "needs_review", ["review_always"]), ("never", "completed", [])]
)
async def test_review_modes(
    make_client: ClientFactory, admin_db: Database, app_db: Database, mode: str, status: str, reasons: list[str]
) -> None:
    uploaded = await upload(
        make_client,
        admin_db,
        pipelineutil.seed_document("born-digital" if mode == "always" else "injected-instructions"),
        org_settings={"processing": {"review_mode": mode, "escalation": False}},
    )
    await process(app_db, uploaded)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.review_reasons) == (status, reasons)


async def test_an_empty_answer_needs_review_for_missing_required_fields(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, apiutil.pdf_with_pages(1))  # no canned answer: all null
    await process(app_db, uploaded)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "needs_review"
    assert extraction.review_reasons == ["missing_required"]
    assert extraction.input_route == "image"


# ---- classification ----------------------------------------------------------------------------------


async def test_auto_classification_picks_the_template(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(
        make_client, admin_db, pipelineutil.seed_document("born-digital"), fields={"template": "auto"}
    )
    llm = pipelineutil.fake_llm()
    llm.provider("a").queue("classify", FakeReply({"template_key": "invoice", "confidence": Decimal("0.93")}))
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.template_key) == ("completed", "invoice")
    assert extraction.template_version_id is not None
    assert extraction.classification == {"template_key": "invoice", "confidence": Decimal("0.93"), "chosen": "invoice"}
    classify_request = llm.provider("a").requests[0]
    assert classify_request.purpose == "classify"
    assert len(classify_request.pages) == 1
    # Every built-in is a candidate, described by its `description` (D-035).
    assert "key: invoice | name: Invoice | document type: invoice | description: A supplier invoice" in (
        classify_request.system
    )
    assert "key: receipt | name: Receipt | document type: receipt | description: A till" in classify_request.system
    assert classify_request.schema["properties"]["template_key"]["enum"] == [
        "credit_note",
        "invoice",
        "purchase_order",
        "receipt",
        "none",
    ]
    body = (await uploaded.get()).json()
    assert body["template"]["key"] == "invoice"
    assert body["document"]["type"] == "invoice"


async def test_auto_classification_offers_only_the_chosen_candidates(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(
        make_client,
        admin_db,
        pipelineutil.seed_document("born-digital"),
        fields={"template": "auto"},
        org_settings={"processing": {"classify_templates": ["receipt", "credit_note"]}},
    )
    llm = pipelineutil.fake_llm()
    llm.provider("a").queue("classify", FakeReply({"template_key": "receipt", "confidence": Decimal("0.8")}))
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.template_key == "receipt"
    classify_request = llm.provider("a").requests[0]
    assert classify_request.schema["properties"]["template_key"]["enum"] == ["credit_note", "receipt", "none"]
    assert "key: invoice" not in classify_request.system


async def test_low_confidence_falls_back_to_the_default_template(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(
        make_client, admin_db, pipelineutil.seed_document("born-digital"), fields={"template": "auto"}
    )
    llm = pipelineutil.fake_llm()
    llm.provider("a").queue("classify", FakeReply({"template_key": "invoice", "confidence": Decimal("0.4")}))
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.template_key) == ("completed", "invoice")
    assert extraction.classification is not None
    assert extraction.classification["chosen"] is None


async def test_no_match_can_fail_as_not_a_document(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(
        make_client,
        admin_db,
        pipelineutil.seed_document("born-digital"),
        fields={"template": "auto"},
        org_settings={"processing": {"classify_fallback": "not_a_document"}},
    )
    await process(app_db, uploaded)  # the Fake classifier answers "none"
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.failure_code) == ("failed", "not_a_document")
    assert extraction.billed_pages == 0
    assert extraction.rendered_pages == 1  # the pages were rendered: the reviewer can still look
    body = (await uploaded.get()).json()
    assert body["error"]["code"] == "not_a_document"


# ---- failures ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("document", "content_type", "filename", "code"),
    [
        (pipelineutil.seed_document("encrypted-pdf"), "application/pdf", "locked.pdf", "pdf_encrypted"),
        (b"%PDF-1.7\nnot really a pdf", "application/pdf", "broken.pdf", "pdf_corrupt"),
        (apiutil.JPEG, "image/jpeg", "photo.jpg", "image_unreadable"),
    ],
)
async def test_document_problems_fail_with_their_code_and_are_not_charged(
    make_client: ClientFactory,
    admin_db: Database,
    app_db: Database,
    document: bytes,
    content_type: str,
    filename: str,
    code: str,
) -> None:
    uploaded = await upload(make_client, admin_db, document, content_type=content_type, filename=filename)
    llm = pipelineutil.fake_llm()
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.failure_code) == ("failed", code)
    assert extraction.billed_pages == 0
    assert llm.provider("a").requests == []
    body = (await uploaded.get()).json()
    assert body["data"] is None
    assert body["error"]["code"] == code
    async with admin_db.sessionmaker() as session:
        failed = (
            await session.execute(select(UsageDaily.failed).where(UsageDaily.organization_id == uploaded.org.id))
        ).scalar_one()
    assert failed == 1


async def test_too_many_pages_found_by_the_pipeline(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, apiutil.pdf_with_pages(1))
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.storage_key is not None
    store = open_blob_store(make_settings())

    async def eleven() -> Any:
        yield apiutil.pdf_with_pages(11)

    await store.put_stream(extraction.storage_key, eleven(), "application/pdf")
    await process(app_db, uploaded)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.failure_code) == ("failed", "too_many_pages")


async def test_model_refusals_everywhere_fail_as_extraction_failed(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    llm = pipelineutil.fake_llm()
    llm.provider("a").queue("extract", ProviderRefusalError("no"))
    llm.provider("b").queue("extract", ProviderRefusalError("no"))
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.failure_code) == ("failed", "extraction_failed")
    assert len(await pipelineutil.calls_of(admin_db, uploaded.id)) == 2


async def test_the_cost_cap_before_any_result_fails_the_extraction(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    llm = pipelineutil.fake_llm(cap=Decimal("0.001"), price=ModelPrice(input=Decimal(1), output=Decimal(10)))
    llm.provider("a").queue("extract", ProviderRefusalError("no", usage=Usage(input_tokens=5000, output_tokens=100)))
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.failure_code) == ("failed", "extraction_failed")
    assert "cost cap" in (extraction.failure_message or "")
    assert extraction.llm_cost_usd == Decimal("0.006000")
    assert llm.provider("b").requests == []


# ---- unavailability, retries, recovery ---------------------------------------------------------------


async def test_all_providers_down_requeues_and_gives_up_after_24_hours(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    frozen = freeze_clock(monkeypatch)
    llm = pipelineutil.fake_llm()
    for name in ("a", "b"):
        llm.provider(name).queue("extract", *(ProviderServerError("503") for _ in range(3)))
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "queued"  # nothing lost, nothing failed
    assert extraction.unavailable_since == frozen.now
    assert extraction.started_at is None
    jobs = await pipelineutil.pending_jobs(admin_db, uploaded.id)
    assert any(job["scheduled_at"] == frozen.now + timedelta(seconds=30) for job in jobs)
    assert len(await pipelineutil.calls_of(admin_db, uploaded.id)) == 6
    response = await uploaded.get()
    assert response.headers["Retry-After"] == "30"  # degraded: poll less often

    frozen.advance(hours=24, seconds=1)
    llm = pipelineutil.fake_llm()
    for name in ("a", "b"):
        llm.provider(name).queue("extract", *(ProviderServerError("503") for _ in range(3)))
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.failure_code) == ("failed", "provider_unavailable")
    assert extraction.billed_pages == 0


async def test_a_provider_back_after_an_outage_completes_the_extraction(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    llm = pipelineutil.fake_llm()
    for name in ("a", "b"):
        llm.provider(name).queue("extract", *(ProviderServerError("503") for _ in range(3)))
    await process(app_db, uploaded, llm)
    await process(app_db, uploaded)  # the re-deferred job runs once providers answer again
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "completed"
    assert extraction.unavailable_since is None
    assert extraction.attempts == 2


async def test_infrastructure_errors_requeue_for_a_procrastinate_retry_then_fail(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))

    async def storage_down(self: object, key: str) -> bytes:
        raise StorageUnavailableError("storage down")

    monkeypatch.setattr(type(open_blob_store(make_settings())), "get_bytes", storage_down)
    with pytest.raises(StorageUnavailableError):
        await process(app_db, uploaded, final=False)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.started_at) == ("queued", None)
    await process(app_db, uploaded, final=True)  # the last attempt: fail instead of raising
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.failure_code) == ("failed", "extraction_failed")


async def test_cancellation_requeues_with_a_fresh_job(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    before = len(await pipelineutil.pending_jobs(admin_db, uploaded.id))

    async def cancelled(*args: object, **kwargs: object) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(engine, "extract", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await process(app_db, uploaded)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "queued"
    assert len(await pipelineutil.pending_jobs(admin_db, uploaded.id)) == before + 1


async def test_the_pipeline_deadline_requeues_like_an_outage(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    monkeypatch.setattr(worker, "DEADLINE_S", 0.3)
    llm = pipelineutil.fake_llm()
    llm.provider("a").queue("extract", FakeReply({}, delay_s=5))
    await process(app_db, uploaded, llm)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "queued"
    assert extraction.unavailable_since is not None


async def test_the_claim_is_idempotent(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    await process(app_db, uploaded)
    llm = pipelineutil.fake_llm()
    await process(app_db, uploaded, llm)  # a duplicate job
    assert llm.provider("a").requests == []
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert (extraction.status, extraction.attempts) == ("completed", 1)
    assert len(await pipelineutil.results_of(admin_db, uploaded.id)) == 2


async def test_a_fresh_claim_by_another_run_is_rechecked_when_it_would_go_stale(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    frozen = freeze_clock(monkeypatch)
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            update(Extraction).where(Extraction.id == uploaded.id).values(status="processing", started_at=frozen.now)
        )
    llm = pipelineutil.fake_llm()
    await process(app_db, uploaded, llm)
    assert llm.provider("a").requests == []
    jobs = await pipelineutil.pending_jobs(admin_db, uploaded.id)
    assert any(job["scheduled_at"] == frozen.now + timedelta(minutes=15, seconds=10) for job in jobs)

    frozen.advance(minutes=16)  # the other run died: its claim is stale now
    await process(app_db, uploaded)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.status == "completed"


async def test_per_organization_concurrency_slots(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    frozen = freeze_clock(monkeypatch)
    settings = make_settings(pipeline_org_concurrency=1)
    async with worker.org_slot(app_db, uploaded.org.id, 1) as slot:
        assert slot == 0
        llm = pipelineutil.fake_llm()
        await process(app_db, uploaded, llm, settings=settings)
        assert llm.provider("a").requests == []
        extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
        assert extraction.status == "queued"
        jobs = await pipelineutil.pending_jobs(admin_db, uploaded.id)
        assert any(job["scheduled_at"] == frozen.now + timedelta(seconds=15) for job in jobs)
    await process(app_db, uploaded, settings=settings)  # the slot is free again
    assert (await pipelineutil.extraction_row(admin_db, uploaded.id)).status == "completed"


async def test_a_deletion_during_processing_leaves_nothing_behind(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    original_extract = engine.extract

    async def delete_then_extract(*args: Any, **kwargs: Any) -> Any:
        response = await uploaded.client.delete(f"/v1/extractions/{uploaded.public_id}", headers=uploaded.org.auth)
        assert response.status_code == 200
        return await original_extract(*args, **kwargs)

    monkeypatch.setattr(engine, "extract", delete_then_extract)
    await process(app_db, uploaded)
    extraction = await pipelineutil.extraction_row(admin_db, uploaded.id)
    assert extraction.deleted_at is not None
    assert await pipelineutil.results_of(admin_db, uploaded.id) == {}
    folder = TEST_STORAGE_DIR / extraction_prefix(uploaded.org.id, uploaded.id)
    assert not folder.exists()  # pages written after the delete were purged


# ---- approval statistics, real worker ----------------------------------------------------------------


async def test_corrections_on_approval_are_counted_per_field(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    await process(app_db, uploaded)
    corrected = pipelineutil.seed_expected("born-digital")
    corrected["invoice_number"] = "INV-2026-0419-A"
    corrected["line_items"][1]["amount"] = Decimal("15.50")
    body = '{"data": ' + apiutil_json(corrected) + "}"
    response = await uploaded.client.post(
        f"/v1/extractions/{uploaded.public_id}/approve",
        content=body,
        headers={**uploaded.org.auth, "Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["provider"] == "a"  # meta describes the pipeline's result
    async with admin_db.sessionmaker() as session:
        counts = {
            row.field_path: (row.extracted_count, row.corrected_count)
            for row in (
                await session.execute(select(FieldCorrection).where(FieldCorrection.organization_id == uploaded.org.id))
            ).scalars()
        }
    assert counts["invoice_number"] == (1, 1)
    assert counts["line_items[].amount"] == (1, 1)
    assert counts["total"] == (1, 0)


def apiutil_json(data: dict[str, Any]) -> str:
    from docextract import jsonutil

    return jsonutil.dumps_str(data)


async def test_a_real_worker_processes_the_queue(make_client: ClientFactory, admin_db: Database) -> None:
    """The Procrastinate task with the default llm.yaml and no provider key: the Fake provider answers
    the seed document from its canned fixtures (D-028)."""
    async with admin_db.engine.begin() as connection:  # other tests' leftovers aren't this test's business
        await connection.execute(
            text("UPDATE procrastinate_jobs SET status = 'cancelled' WHERE status = 'todo' AND queue_name = 'extract'")
        )
    settings = make_settings()
    uploaded = await upload(make_client, admin_db, pipelineutil.seed_document("credit-note"), settings=settings)
    await run_worker(settings, name="t", queues=["extract"], concurrency=1, wait=False, install_signal_handlers=False)
    body = (await uploaded.get()).json()
    assert body["status"] == "completed"
    assert body["meta"]["provider"] == "fake"
    assert body["data"]["total"] == -59
    assert '"total":-59.00' in (await uploaded.get()).text


async def test_pipeline_tables_are_isolated_by_rls(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    from docextract.db.rls import tenant_session

    first = await upload(make_client, admin_db, pipelineutil.seed_document("born-digital"))
    second = await upload(make_client, admin_db, pipelineutil.seed_document("credit-note"))
    for uploaded in (first, second):
        await process(app_db, uploaded)
    for table in ("llm_calls", "usage_daily", "field_corrections"):
        async with tenant_session(app_db, first.org.id) as session:
            orgs = set((await session.execute(text(f"SELECT DISTINCT organization_id FROM {table}"))).scalars())
        assert orgs == {first.org.id}, table
        async with app_db.sessionmaker() as session:  # no org set: nothing at all
            assert (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == 0, table
