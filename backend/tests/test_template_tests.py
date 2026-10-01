"""Test on sample (D-035): a template draft run on one of the organization's documents in the background —
the result only on the test run, the document untouched, no webhooks, LLM calls recorded against the test,
pages charged like a re-run and released on failure, data purged after 24 h or with the document."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text

from docextract import clock
from docextract.analytics.models import UsageDaily
from docextract.auth.permissions import Role
from docextract.billing.credits import NoopCredits
from docextract.db.engine import Database
from docextract.extractions.models import Extraction, ExtractionResult
from docextract.ids import decode_public_id
from docextract.llm.base import ProviderServerError
from docextract.llm.models import LlmCall
from docextract.templates import testing
from docextract.templates.models import TemplateTest
from docextract.webhooks.models import WebhookDelivery

from . import pipelineutil
from .authutil import API, ClientFactory
from .dashboardutil import World, make_world, process

DRAFT: dict[str, Any] = {
    "name": "Invoice with PO",
    "document_type": "invoice",
    "fields": [
        {"key": "invoice_number", "type": "string", "required": True},
        {"key": "po_reference", "type": "string", "description": "Buyer's purchase order number."},
        {"key": "subtotal", "type": "money"},
        {"key": "tax_total", "type": "money"},
        {"key": "total", "type": "money", "required": True},
    ],
    "rules": [{"id": "totals", "type": "add_equals", "operands": ["subtotal", "tax_total"], "target": "total"}],
}


async def setup(world: World, app_db: Database, case: str = "born-digital") -> str:
    """A processed sample document and an org template `invoice_po` (one published version)."""
    ext = await world.upload(case, template="invoice")
    await process(world, app_db, ext)
    created = await world.post("/org/templates", json={"key": "invoice_po", "definition": DRAFT})
    assert created.status_code == 201, created.text
    published = await world.post("/org/templates/invoice_po/publish", json={"revision": 1})
    assert published.status_code == 200
    return ext


async def start(world: World, ext: str, definition: dict[str, Any] | None = None) -> dict[str, Any]:
    response = await world.post(
        "/org/templates/invoice_po/tests", json={"document": ext, "definition": definition or DRAFT}
    )
    assert response.status_code == 202, response.text
    body: dict[str, Any] = response.json()
    return body


async def run(world: World, app_db: Database, test_id: str, llm: pipelineutil.FakeLLM | None = None) -> dict[str, Any]:
    llm = llm or pipelineutil.fake_llm({"classify": ["a"], "extract": ["a"]})
    async with pipelineutil.pipeline_resources(world.settings, app_db, llm) as res:
        await testing.run_test(res, world.org.id, decode_public_id("tst", test_id))
    body: dict[str, Any] = (await world.get(f"/org/templates/invoice_po/tests/{test_id}")).json()
    return body


async def test_a_draft_runs_on_a_sample_without_touching_it(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    before = (await world.get(f"/extractions/{ext}")).json()
    pages_before = (await world.get("/org/overview")).json()["period"]["pages_used"]
    unsaved = {**DRAFT, "fields": [*DRAFT["fields"], {"key": "notes", "type": "string"}]}

    queued = await start(world, ext, unsaved)
    assert queued["status"] == "queued"
    assert queued["document"] == {"id": ext, "file_name": "born-digital.pdf", "pages": 1}
    assert (queued["pages"], queued["billed_pages"]) == (1, 1)
    assert queued["created_by"] == "Ada Reviewer"
    assert queued["definition"]["fields"][-1]["key"] == "notes"  # the unsaved state was tested
    async with admin_db.sessionmaker() as session:
        jobs = await session.execute(
            select(func.count()).select_from(TemplateTest).where(TemplateTest.organization_id == world.org.id)
        )
        assert jobs.scalar_one() == 1

    result = await run(world, app_db, queued["id"])
    assert result["status"] == "completed", result
    assert result["data"]["invoice_number"] == "INV-2026-0419"
    assert result["data"]["po_reference"] is None
    assert result["data"]["notes"] is None
    assert result["data"]["total"] == expected_total()  # a decimal string (D-017)
    assert result["validation"]["passed"] is True
    assert result["error"] is None
    assert (result["provider"], result["input_route"], result["purged"]) == ("a", "text", False)
    assert result["finished_at"] is not None
    listed = (await world.get("/org/templates/invoice_po/tests")).json()
    assert [test["id"] for test in listed] == [queued["id"]]

    # The document is untouched: same status, run and results; its activity doesn't show the test's calls.
    after = (await world.get(f"/extractions/{ext}")).json()
    assert (after["status"], after["run"], after["result"]) == (before["status"], before["run"], before["result"])
    activity = (await world.get(f"/extractions/{ext}/activity")).json()["events"]
    llm_events = [event for event in activity if event["type"] == "llm_call"]
    assert len(llm_events) == 1
    async with admin_db.sessionmaker() as session:
        extraction_id = decode_public_id("ext", ext)
        results = (
            await session.execute(select(func.count()).where(ExtractionResult.extraction_id == extraction_id))
        ).scalar_one()
        assert results == 2  # raw + validated of the document's own run
        test_calls = (
            await session.execute(
                select(LlmCall.purpose).where(LlmCall.template_test_id == decode_public_id("tst", queued["id"]))
            )
        ).scalars()
        assert list(test_calls) == ["extract"]
        deliveries = (
            await session.execute(select(func.count()).where(WebhookDelivery.organization_id == world.org.id))
        ).scalar_one()
        assert deliveries == 0
        usage = (
            await session.execute(select(UsageDaily).where(UsageDaily.organization_id == world.org.id))
        ).scalar_one()
        assert (usage.documents, usage.pages) == (1, 2)  # the test's page counts, the test isn't a document
    # Charged like a re-run.
    assert (await world.get("/org/overview")).json()["period"]["pages_used"] == pages_before + 1


def expected_total() -> str:
    return str(pipelineutil.seed_expected("born-digital")["total"])


async def test_a_failed_test_is_not_charged(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    pages_before = (await world.get("/org/overview")).json()["period"]["pages_used"]
    queued = await start(world, ext)
    llm = pipelineutil.fake_llm({"extract": ["a", "b"]})
    for name in ("a", "b"):
        llm.provider(name).queue("extract", *(ProviderServerError("503") for _ in range(3)))
    result = await run(world, app_db, queued["id"], llm)
    assert result["status"] == "failed"
    assert result["error"]["code"] == "provider_unavailable"
    assert (result["billed_pages"], result["data"]) == (0, None)
    assert (await world.get("/org/overview")).json()["period"]["pages_used"] == pages_before
    async with admin_db.sessionmaker() as session:
        calls = (
            await session.execute(
                select(func.count()).where(LlmCall.template_test_id == decode_public_id("tst", queued["id"]))
            )
        ).scalar_one()
        assert calls == 6  # every attempt is recorded


async def test_a_test_run_is_claimed_once(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    queued = await start(world, ext)
    first = await run(world, app_db, queued["id"])
    second = await run(world, app_db, queued["id"])  # a duplicate job finds it finished
    assert first["finished_at"] == second["finished_at"]


async def test_test_data_is_purged(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    finished = await run(world, app_db, (await start(world, ext))["id"])
    assert finished["data"] is not None

    # After 24 h by the maintenance task.
    async with app_db.sessionmaker() as session, session.begin():
        assert await testing.purge_old(session, clock.utcnow()) == 0
    async with app_db.sessionmaker() as session, session.begin():
        assert await testing.purge_old(session, clock.utcnow() + timedelta(hours=25)) >= 1
    purged = (await world.get(f"/org/templates/invoice_po/tests/{finished['id']}")).json()
    assert (purged["purged"], purged["data"], purged["validation"], purged["definition"]) == (True, None, None, None)
    assert purged["billed_pages"] == 1  # the usage record stays

    # At once when the sample is deleted.
    other = (await run(world, app_db, (await start(world, ext))["id"]))["id"]
    deleted = await world.client.delete(f"{API}/extractions/{ext}", headers=world.headers)
    assert deleted.status_code == 200, deleted.text
    gone = (await world.get(f"/org/templates/invoice_po/tests/{other}")).json()
    assert (gone["purged"], gone["data"]) == (True, None)
    refused = await world.post("/org/templates/invoice_po/tests", json={"document": ext, "definition": DRAFT})
    assert refused.status_code == 404


async def test_a_test_that_never_finishes_is_failed(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    queued = await start(world, ext)
    assert await testing.fail_abandoned(app_db, NoopCredits(), clock.utcnow()) == 0
    assert await testing.fail_abandoned(app_db, NoopCredits(), clock.utcnow() + timedelta(hours=3)) >= 1
    abandoned = (await world.get(f"/org/templates/invoice_po/tests/{queued['id']}")).json()
    assert (abandoned["status"], abandoned["billed_pages"]) == ("failed", 0)
    assert abandoned["error"]["code"] == "extraction_failed"


async def test_samples_and_definitions_are_checked(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    for body, status, code in (
        ({"document": ext, "definition": {"name": "x"}}, 400, "invalid_template"),
        ({"document": "ext_nope", "definition": DRAFT}, 404, "not_found"),
        ({"document": "tpl_01J00000000000000000000000", "definition": DRAFT}, 404, "not_found"),
    ):
        response = await world.post("/org/templates/invoice_po/tests", json=body)
        assert response.status_code == status, (body, response.text)
        assert response.json()["error"]["code"] == code
    # Built-ins can't be tested directly (duplicate them first); another org's documents don't exist here.
    builtin = await world.post("/org/templates/invoice/tests", json={"document": ext, "definition": DRAFT})
    assert builtin.status_code == 404
    other = await make_world(make_client, admin_db, role=Role.DEVELOPER)
    await other.post("/org/templates", json={"key": "invoice_po", "definition": DRAFT})
    foreign = await other.post("/org/templates/invoice_po/tests", json={"document": ext, "definition": DRAFT})
    assert foreign.status_code == 404
    assert (await other.get("/org/templates/invoice_po/tests")).json() == []
    # Archived templates are read-only.
    await world.post("/org/templates/invoice_po/archive")
    archived = await world.post("/org/templates/invoice_po/tests", json={"document": ext, "definition": DRAFT})
    assert archived.json()["error"]["code"] == "template_archived"


async def test_samples_that_went_away_or_cant_be_read_fail_the_test_uncharged(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    extraction_id = decode_public_id("ext", ext)

    # The file is gone from storage while the row still points at it.
    queued = await start(world, ext)
    async with admin_db.sessionmaker() as session, session.begin():
        extraction = await session.get(Extraction, extraction_id)
        assert extraction is not None
        stored_key = extraction.storage_key
        extraction.storage_key = f"{stored_key}.missing"
    missing = await run(world, app_db, queued["id"])
    assert (missing["status"], missing["billed_pages"]) == ("failed", 0)
    assert missing["error"]["message"] == "The sample document is missing from storage."

    # Deleted between queueing and running.
    async with admin_db.sessionmaker() as session, session.begin():
        extraction = await session.get(Extraction, extraction_id)
        assert extraction is not None
        extraction.storage_key = stored_key
    queued = await start(world, ext)
    assert (await world.client.delete(f"{API}/extractions/{ext}", headers=world.headers)).status_code == 200
    deleted = await run(world, app_db, queued["id"])
    assert (deleted["status"], deleted["error"]["code"]) == ("failed", "extraction_failed")

    # A document the pipeline can't open fails with its own code.
    encrypted = await world.upload("encrypted-pdf", template="invoice")
    failed = await run(world, app_db, (await start(world, encrypted))["id"])
    assert (failed["status"], failed["error"]["code"], failed["billed_pages"]) == ("failed", "pdf_encrypted", 0)


async def test_purged_samples_cant_be_tested(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    async with admin_db.sessionmaker() as session, session.begin():
        extraction = await session.get(Extraction, decode_public_id("ext", ext))
        assert extraction is not None
        extraction.storage_key = None
        extraction.purged_at = clock.utcnow()
    refused = await world.post("/org/templates/invoice_po/tests", json={"document": ext, "definition": DRAFT})
    assert refused.status_code == 400
    assert "no longer stored" in refused.json()["error"]["message"]


async def test_busy_organizations_and_internal_errors(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await setup(world, app_db)
    queued = await start(world, ext)
    test_id = decode_public_id("tst", queued["id"])

    @asynccontextmanager
    async def no_slot(*_args: object) -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(testing.pipeline, "org_slot", no_slot)
    still = await run(world, app_db, queued["id"])
    assert still["status"] == "queued"  # deferred until a slot frees up
    async with admin_db.engine.connect() as connection:
        jobs = await connection.execute(
            text("SELECT count(*) FROM procrastinate_jobs WHERE args->>'test_id' = :id AND status = 'todo'"),
            {"id": str(test_id)},
        )
        assert jobs.scalar_one() == 2  # the original job and the re-deferred one
    monkeypatch.undo()

    async def broken(*_args: object) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr(testing, "_process", broken)
    failed = await run(world, app_db, queued["id"])
    assert (failed["status"], failed["error"]["message"]) == ("failed", "An internal error stopped the test.")
