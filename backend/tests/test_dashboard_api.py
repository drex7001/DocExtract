"""The dashboard's documents API (Appendix D; D-017, D-033): upload from the playground, the review flow
(detail with the template, money as decimal strings, live validation, corrections, approval, activity),
re-runs in place, delete, list filters and search, CSV/XLSX export, processing and retention settings,
the overview, templates for pickers, and the FakeProvider flag in `/meta` — through the real app, a real
pipeline run on the Fake provider and RLS."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from xml.etree import ElementTree

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from docextract.analytics.models import FieldCorrection
from docextract.app import create_app
from docextract.audit.models import AuditLogEntry
from docextract.auth.models import User
from docextract.auth.permissions import Role
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.extractions import export, retention
from docextract.ids import decode_public_id, encode_public_id
from docextract.llm.base import ProviderRefusalError
from docextract.llm.config import LLMStatus, llm_status
from docextract.orgs.models import Membership, Organization
from docextract.storage.base import BlobNotFoundError
from docextract.storage.keys import original_key, page_image_key

from . import apiutil, pipelineutil
from .authutil import API, ClientFactory, browser, create_org, create_user, freeze_clock, login
from .conftest import make_settings


@dataclass
class World:
    app: FastAPI
    settings: Settings
    client: httpx.AsyncClient
    user: User
    org: Organization

    @property
    def headers(self) -> dict[str, str]:
        return {"X-DocExtract-Org": self.org.slug}

    async def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.client.get(f"{API}{path}", headers=self.headers, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return await self.client.post(f"{API}{path}", headers=self.headers, **kwargs)

    async def upload(self, case: str = "injected-instructions", **fields: str) -> str:
        body, content_type = apiutil.multipart(
            [
                *((name, None, None, value.encode()) for name, value in fields.items()),
                ("file", f"{case}.pdf", "application/pdf", pipelineutil.seed_document(case)),
            ]
        )
        response = await self.client.post(
            f"{API}/extractions", content=body, headers={**self.headers, "Content-Type": content_type}
        )
        assert response.status_code == 202, response.text
        public_id: str = response.json()["id"]
        return public_id


async def make_world(
    make_client: ClientFactory, admin_db: Database, *, role: str = Role.DEVELOPER, **settings: object
) -> World:
    app_settings = make_settings(**settings)
    app = create_app(app_settings)
    user = await create_user(admin_db, name="Ada Reviewer")
    org = await create_org(admin_db, (user, role))
    client = await browser(make_client, app=app)
    assert (await login(client, user.email)).status_code == 200
    return World(app, app_settings, client, user, org)


async def join(world: World, make_client: ClientFactory, admin_db: Database, role: str) -> World:
    """Another member of the same organization, signed in with their own browser."""
    user = await create_user(admin_db, name=f"{role} member")
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Membership(organization_id=world.org.id, user_id=user.id, role=role))
    client = await browser(make_client, app=world.app)
    assert (await login(client, user.email)).status_code == 200
    return World(world.app, world.settings, client, user, world.org)


async def process(world: World, app_db: Database, public_id: str, llm: pipelineutil.FakeLLM | None = None) -> None:
    llm = llm or pipelineutil.fake_llm({"classify": ["a"], "extract": ["a"]})  # no escalation: review
    async with pipelineutil.pipeline_resources(world.settings, app_db, llm) as res:
        await pipelineutil.run_pipeline(res, world.org.id, decode_public_id("ext", public_id))


def _check(detail: dict[str, Any], rule: str) -> dict[str, Any]:
    result: dict[str, Any] = next(c for c in detail["result"]["validation"]["checks"] if c["rule"] == rule)
    return result


# ---- the review flow -----------------------------------------------------------------------------------


async def test_upload_review_correct_approve(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    ext = await world.upload(template="invoice", metadata='{"batch": "B-7", "rate": 1.50}')
    queued = (await world.get(f"/extractions/{ext}")).json()
    assert (queued["status"], queued["source"], queued["mode"], queued["run"]) == ("queued", "dashboard", "live", 1)
    assert queued["uploaded_by"] == "Ada Reviewer"
    assert queued["metadata"] == {"batch": "B-7", "rate": "1.50"}  # decimals as strings everywhere (D-017)

    await process(world, app_db, ext)
    detail = (await world.get(f"/extractions/{ext}")).json()
    assert detail["status"] == "needs_review"
    assert detail["review_reasons"] == ["validation_failed"]
    data = detail["result"]["data"]
    # Money and numbers arrive as exact decimal strings; integers too.
    assert (data["subtotal"], data["tax_total"], data["total"]) == ("300.00", "18.00", "0")
    assert data["line_items"][0] == {
        "description": "Ergonomic keyboard",
        "quantity": "2",
        "unit_price": "85.00",
        "amount": "170.00",
    }
    assert _check(detail, "totals_add")["passed"] is False
    assert detail["template_detail"]["key"] == "invoice"
    assert detail["template_detail"]["definition"]["fields"][0]["key"] == "invoice_number"
    tolerance = next(r for r in detail["template_detail"]["definition"]["rules"] if r["id"] == "totals_add")
    assert tolerance["tolerance"] == "0.02"
    assert sorted(row["kind"] for row in detail["history"]) == ["raw", "validated"]
    assert detail["machine"]["provider"] == "a"

    # The review queue: needs_review, oldest first.
    queue = (await world.get("/extractions", params={"status": "needs_review", "order": "oldest"})).json()
    assert [item["id"] for item in queue["data"]] == [ext]

    # Live validation on the server (§11): the fixed total passes, nothing is stored.
    fixed = {**data, "total": "318.00"}
    checked = await world.post("/validate", json={"template": "invoice", "version": 1, "data": fixed})
    assert checked.status_code == 200, checked.text
    assert checked.json()["problems"] == []
    assert checked.json()["validation"]["passed"] is True
    assert checked.json()["data"]["total"] == "318.00"
    broken = await world.post("/validate", json={"template": "invoice", "data": {**data, "total": "12,5"}})
    assert broken.json()["problems"] == ["total: expected a number"]

    # Save the correction (not approved yet).
    saved = await world.client.put(f"{API}/extractions/{ext}/correction", json={"data": fixed}, headers=world.headers)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["status"] == "needs_review"
    assert body["result"]["kind"] == "corrected"
    assert body["result"]["created_by"] == "Ada Reviewer"
    assert body["result"]["data"]["total"] == "318.00"
    assert body["result"]["validation"]["passed"] is True
    assert body["machine"]["data"]["total"] == "0"
    bad = await world.client.put(
        f"{API}/extractions/{ext}/correction", json={"data": {**fixed, "surprise": 1}}, headers=world.headers
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["details"] == ["surprise: unknown field"]

    # The public API returns the corrected data as exact JSON numbers.
    key, _ = await apiutil.create_api_key(admin_db, world.org.id)
    api = await make_client(app=world.app)
    public = await api.get(f"/v1/extractions/{ext}", headers=apiutil.bearer(key))
    assert b'"total":318.00' in public.content
    assert public.json()["purged_at"] is None

    approved = await world.post(f"/extractions/{ext}/approve", json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    assert approved.json()["approved_by"] == "Ada Reviewer"
    assert (await world.post(f"/extractions/{ext}/approve", json={})).status_code == 200  # idempotent
    rejected = await world.client.put(
        f"{API}/extractions/{ext}/correction", json={"data": fixed}, headers=world.headers
    )
    assert rejected.status_code == 400

    # Approving counts the fields the run's corrections changed (Quality page, M9).
    async with admin_db.sessionmaker() as session:
        corrected = {
            row.field_path: row.corrected_count
            for row in (
                await session.execute(select(FieldCorrection).where(FieldCorrection.organization_id == world.org.id))
            ).scalars()
        }
    assert corrected["total"] == 1
    assert corrected["subtotal"] == 0

    activity = (await world.get(f"/extractions/{ext}/activity")).json()["events"]
    kinds = [(event["type"], event["action"]) for event in activity]
    assert kinds[0] == ("uploaded", "uploaded")
    assert ("llm_call", "extract") in kinds
    assert ("result", "validated") in kinds
    assert ("audit", "extraction.corrected") in kinds
    assert ("audit", "extraction.approved") in kinds
    corrected_event = next(e for e in activity if e["action"] == "extraction.corrected")
    assert corrected_event["actor"] == "Ada Reviewer"
    assert corrected_event["detail"]["fields"] == ["total"]
    call = next(e for e in activity if e["type"] == "llm_call")
    assert call["detail"]["provider"] == "a"
    assert isinstance(call["detail"]["cost_usd"], str)


async def test_approve_with_data_in_one_step(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.REVIEWER)
    ext = await world.upload(template="invoice")
    await process(world, app_db, ext)
    data = (await world.get(f"/extractions/{ext}")).json()["result"]["data"]
    response = await world.post(f"/extractions/{ext}/approve", json={"data": {**data, "total": "318.00"}})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"
    assert response.json()["result"]["data"]["total"] == "318.00"


# ---- re-run --------------------------------------------------------------------------------------------


async def test_rerun_in_place(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    ext = await world.upload(template="invoice")
    await process(world, app_db, ext)
    data = (await world.get(f"/extractions/{ext}")).json()["result"]["data"]
    await world.client.put(
        f"{API}/extractions/{ext}/correction", json={"data": {**data, "total": "318.00"}}, headers=world.headers
    )
    assert (await world.post(f"/extractions/{ext}/approve", json={})).status_code == 200
    before = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", ext))

    world.app.state.llm_status = LLMStatus(fake=False, escalate=False)
    refused = await world.post(f"/extractions/{ext}/rerun", json={"template": "invoice", "route": "escalate"})
    assert refused.status_code == 400
    world.app.state.llm_status = LLMStatus(fake=False, escalate=True)
    assert (await world.post(f"/extractions/{ext}/rerun", json={"template": "auto", "version": 1})).status_code == 400
    assert (await world.post(f"/extractions/{ext}/rerun", json={"template": "nope"})).status_code == 404

    rerun = await world.post(
        f"/extractions/{ext}/rerun", json={"template": "invoice", "version": 1, "route": "escalate"}
    )
    assert rerun.status_code == 200, rerun.text
    body = rerun.json()
    assert (body["status"], body["run"], body["llm_route"]) == ("queued", 2, "escalate")
    assert body["approved_at"] is None
    assert body["approved_by"] is None
    assert body["result"] is None  # the new run has no result yet; the history keeps run 1
    assert {row["run"] for row in body["history"]} == {1}
    again = await world.post(f"/extractions/{ext}/rerun", json={"template": "invoice"})
    assert again.status_code == 400  # still queued

    # The public API sees the new run too: queued, no data, poll again.
    key, _ = await apiutil.create_api_key(admin_db, world.org.id)
    api = await make_client(app=world.app)
    public = await api.get(f"/v1/extractions/{ext}", headers=apiutil.bearer(key))
    assert (public.json()["status"], public.json()["data"], public.headers["retry-after"]) == ("queued", None, "3")

    llm = pipelineutil.fake_llm({"classify": ["a"], "extract": ["b"], "escalate": ["a"]})
    await process(world, app_db, ext, llm)
    done = (await world.get(f"/extractions/{ext}")).json()
    assert done["status"] == "completed"  # the escalate route's answer has the printed total
    assert done["result"]["kind"] == "validated"
    assert done["result"]["data"]["total"] == "318.00"
    assert {row["run"] for row in done["history"]} == {1, 2}
    assert [row["kind"] for row in done["history"] if row["run"] == 1].count("corrected") == 1
    calls = await pipelineutil.calls_of(admin_db, decode_public_id("ext", ext))
    assert [call.purpose for call in calls][-1] == "escalate"
    assert all(call.provider == "a" for call in calls if call.purpose == "escalate")
    assert not any(call.provider == "b" for call in calls)  # the extract route was not used for run 2
    after = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", ext))
    assert after.billed_pages == 2 * before.billed_pages  # a user re-run is charged again (§14.4)
    async with admin_db.sessionmaker() as session:
        audit = (
            await session.execute(
                select(AuditLogEntry).where(AuditLogEntry.subject == ext, AuditLogEntry.action == "extraction.rerun")
            )
        ).scalar_one()
    assert audit.meta["route"] == "escalate"
    assert audit.meta["run"] == 2


async def test_failed_rerun_keeps_earlier_billing(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await world.upload(case="born-digital", template="invoice")
    await process(world, app_db, ext)
    first = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", ext))
    assert first.status == "completed"
    response = await world.post(f"/extractions/{ext}/rerun", json={"template": "invoice"})
    assert response.status_code == 200
    assert (await pipelineutil.extraction_row(admin_db, first.id)).billed_pages == 2 * first.billed_pages  # reserved
    llm = pipelineutil.fake_llm({"extract": ["a"]})
    llm.provider("a").queue("extract", ProviderRefusalError("no"))
    await process(world, app_db, ext, llm)
    row = await pipelineutil.extraction_row(admin_db, first.id)
    assert (row.run, row.status, row.failure_code) == (2, "failed", "extraction_failed")
    assert row.billed_pages == first.billed_pages  # the failed run is released; run 1 stays billed
    detail = (await world.get(f"/extractions/{ext}")).json()
    assert detail["error"]["code"] == "extraction_failed"
    assert detail["result"] is None  # run 2 has no result; run 1's stays in the history
    assert {row["run"] for row in detail["history"]} == {1}


# ---- delete, files, permissions ------------------------------------------------------------------------


async def test_pages_original_and_delete(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    ext = await world.upload(case="born-digital", template="invoice")
    await process(world, app_db, ext)
    files = (await world.get(f"/extractions/{ext}/files")).json()
    assert [page["number"] for page in files["pages"]] == [1]
    assert "/files/" in files["pages"][0]["url"]
    image = await world.client.get(files["pages"][0]["url"])
    assert image.status_code == 200
    assert image.content[:3] == b"\xff\xd8\xff"  # a JPEG
    downloaded = await world.client.get(files["original"]["url"])
    assert downloaded.status_code == 200
    assert downloaded.headers["content-disposition"].startswith("attachment")
    assert downloaded.content == pipelineutil.seed_document("born-digital")

    reviewer = await join(world, make_client, admin_db, Role.REVIEWER)
    forbidden = await reviewer.client.delete(f"{API}/extractions/{ext}", headers=reviewer.headers)
    assert forbidden.status_code == 403
    deleted = await world.client.delete(f"{API}/extractions/{ext}", headers=world.headers)
    assert deleted.status_code == 200, deleted.text
    assert (await world.get(f"/extractions/{ext}")).status_code == 404
    row = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", ext))
    assert row.deleted_at is not None
    assert row.search_text is None


async def test_other_organizations_see_nothing(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await world.upload(template="invoice")
    other = await make_world(make_client, admin_db)
    for method, path in (
        ("GET", f"/extractions/{ext}"),
        ("GET", f"/extractions/{ext}/activity"),
        ("GET", f"/extractions/{ext}/files"),
        ("POST", f"/extractions/{ext}/approve"),
        ("POST", f"/extractions/{ext}/rerun"),
        ("DELETE", f"/extractions/{ext}"),
    ):
        json_body = {"template": "invoice"} if path.endswith("rerun") else {} if method == "POST" else None
        response = await other.client.request(method, f"{API}{path}", headers=other.headers, json=json_body)
        assert response.status_code == 404, (method, path, response.text)
    listed = (await other.get("/extractions", params={"q": ext})).json()
    assert listed["data"] == []
    # Someone else's organization slug is not found either (not a member).
    response = await other.client.get(f"{API}/extractions", headers=world.headers)
    assert response.status_code == 404
    anonymous = await make_client(app=world.app)
    assert (await anonymous.get(f"{API}/extractions", headers=world.headers)).status_code == 401


async def test_list_filters_search_and_cursors(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    first = await world.upload(case="born-digital", template="invoice")
    second = await world.upload(case="injected-instructions", template="invoice")
    third = await world.upload(case="born-digital", template="invoice")
    await process(world, app_db, first)
    await process(world, app_db, second)
    key, _ = await apiutil.create_api_key(admin_db, world.org.id)
    api = await make_client(app=world.app)
    via_api = apiutil.extraction_uuid(
        await apiutil.upload(api, key, pipelineutil.seed_document("comma-decimal"), filename="Lieferung.pdf")
    )

    async def ids(**params: Any) -> list[str]:
        response = await world.get("/extractions", params=params)
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()["data"]]

    api_ext = encode_public_id("ext", via_api)
    assert await ids() == [api_ext, third, second, first]  # newest first
    assert await ids(status=["needs_review"]) == [second]
    assert set(await ids(status=["completed", "needs_review"])) == {first, second}
    assert await ids(source="dashboard", status=["queued"]) == [third]
    assert len(await ids(source="api")) == 1
    # Search: file name, key field values (after processing), an id.
    assert await ids(q="lieferung") == [api_ext]
    assert await ids(q="INV-2026-0419") == [first]
    assert await ids(q="sentinel office") == [second]
    assert await ids(q=third) == [third]
    assert await ids(q="100%_") == []

    # Cursor pagination, newest first and oldest first (the review queue).
    page = (await world.get("/extractions", params={"limit": 1, "source": "dashboard"})).json()
    assert page["data"][0]["id"] == third
    assert page["has_more"] is True
    following = (
        await world.get("/extractions", params={"limit": 1, "source": "dashboard", "cursor": page["next_cursor"]})
    ).json()
    assert following["data"][0]["id"] == second
    oldest = (await world.get("/extractions", params={"limit": 2, "order": "oldest", "source": "dashboard"})).json()
    assert [item["id"] for item in oldest["data"]] == [first, second]
    assert (await world.get("/extractions", params={"cursor": "bogus"})).status_code == 400


# ---- export --------------------------------------------------------------------------------------------


def _xlsx_rows(content: bytes) -> dict[str, list[list[str]]]:
    """The cell texts of every sheet, by sheet name (inline or shared strings, numbers as written)."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")) for si in root.findall("m:si", ns)]
        workbook = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        rels = ElementTree.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        targets = {rel.get("Id"): rel.get("Target") for rel in rels}
        sheets: dict[str, list[list[str]]] = {}
        listed = workbook.find("m:sheets", ns)
        for sheet in list(listed) if listed is not None else []:
            xml = ElementTree.fromstring(archive.read(f"xl/{targets[sheet.get(rel_ns)]}"))
            rows = []
            for row in xml.iter(f"{{{ns['m']}}}row"):
                cells: list[str] = []
                for cell in row.findall("m:c", ns):
                    column = 0
                    for letter in re.match(r"[A-Z]+", cell.get("r", "A")).group(0):  # type: ignore[union-attr]
                        column = column * 26 + ord(letter) - 64
                    cells.extend([""] * (column - 1 - len(cells)))  # empty cells are not written
                    kind, value = cell.get("t"), cell.find("m:v", ns)
                    if kind == "inlineStr":
                        cells.append("".join(t.text or "" for t in cell.iter(f"{{{ns['m']}}}t")))
                    elif kind == "s" and value is not None:
                        cells.append(shared[int(value.text or 0)])
                    else:
                        cells.append(value.text or "" if value is not None else "")
                rows.append(cells)
            sheets[str(sheet.get("name"))] = rows
    return sheets


async def test_export_csv_and_xlsx(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await make_world(make_client, admin_db)
    ext = await world.upload(case="born-digital", template="invoice")
    await process(world, app_db, ext)
    data = (await world.get(f"/extractions/{ext}")).json()["result"]["data"]
    injected = {**data, "vendor": {**data["vendor"], "name": '=HYPERLINK("http://evil")'}}
    saved = await world.client.put(
        f"{API}/extractions/{ext}/correction", json={"data": injected}, headers=world.headers
    )
    assert saved.status_code == 200, saved.text
    other = await world.upload(case="born-digital", template="invoice")  # queued: no data yet

    response = await world.post("/extractions/export", json={"format": "csv"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"].startswith('attachment; filename="documents-')
    text = response.content.decode("utf-8")
    assert text.startswith("﻿")
    rows = list(csv.DictReader(io.StringIO(text.removeprefix("﻿"))))
    assert [row["id"] for row in rows] == [other, ext]
    row = rows[1]
    assert row["total"] == "165.20"  # verbatim, not 165.2
    assert row["line_items"].startswith('[{"description":"A4 Paper 80gsm"')
    assert '"unit_price":12.50' in row["line_items"]
    assert row["vendor.name"] == '\'=HYPERLINK("http://evil")'  # formula injection guard
    assert row["template_version"] == "1"
    assert rows[0]["total"] == ""
    assert rows[0]["status"] == "queued"

    selected = await world.post("/extractions/export", json={"format": "xlsx", "ids": [ext]})
    assert selected.status_code == 200, selected.text
    assert selected.headers["content-type"].startswith("application/vnd.openxmlformats")
    sheets = _xlsx_rows(selected.content)
    assert list(sheets) == ["Documents", "line_items"]
    documents = sheets["Documents"]
    header, first = documents[0], documents[1]
    assert first[header.index("id")] == ext
    assert Decimal(first[header.index("total")]) == Decimal("165.20")
    assert first[header.index("vendor.name")] == '=HYPERLINK("http://evil")'  # a string cell, not a formula
    items = sheets["line_items"]
    assert items[0][:3] == ["document_id", "position", "description"]
    assert items[1][:3] == [ext, "1", "A4 Paper 80gsm"]
    assert len(items) == 3

    monkeypatch.setattr(export, "EXPORT_LIMIT", 1)
    too_many = await world.post("/extractions/export", json={"format": "csv"})
    assert too_many.status_code == 400
    assert too_many.json()["error"]["matches"] == 2
    bad_id = await world.post("/extractions/export", json={"format": "csv", "ids": ["nope"]})
    assert bad_id.status_code == 400
    async with admin_db.sessionmaker() as session:
        exported = (
            await session.execute(
                select(AuditLogEntry).where(
                    AuditLogEntry.organization_id == world.org.id, AuditLogEntry.action == "extractions.exported"
                )
            )
        ).scalars()
        assert len(list(exported)) == 2


def test_export_layout_unions_templates() -> None:
    from docextract.templates.definition import TemplateDefinition

    a = TemplateDefinition.model_validate(
        {
            "name": "A",
            "document_type": "invoice",
            "fields": [
                {"key": "total", "type": "money"},
                {"key": "vendor", "type": "object", "fields": [{"key": "name", "type": "string"}]},
                {"key": "tags", "type": "array", "items": {"type": "string"}},
            ],
        }
    )
    b = TemplateDefinition.model_validate(
        {
            "name": "B",
            "document_type": "receipt",
            "fields": [{"key": "merchant", "type": "string"}, {"key": "total", "type": "money"}],
        }
    )
    layout = export.layout_for([a, b])
    assert layout.scalars == ["total", "vendor.name", "tags", "merchant"]
    assert layout.arrays == {"tags": []}
    assert layout.object_arrays == set()
    row = export.ExportRow(
        base={"id": "ext_1"}, data={"total": Decimal("1.50"), "vendor": {"name": "-5"}, "tags": ["x"]}
    )
    cells = export.row_cells(row, layout)[len(export.BASE_COLUMNS) :]
    assert export.csv_chunk([cells]).decode() == '1.50,\'-5,"[""x""]",\r\n'


# ---- settings, overview, templates, meta ---------------------------------------------------------------


async def test_processing_and_retention_settings(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.ADMIN)
    settings = (await world.get("/org/settings")).json()
    assert settings == {
        "processing": {
            "default_template": "invoice",
            "review_mode": "auto",
            "escalation": True,
            "classify_fallback": "default_template",
            "classify_templates": None,
        },
        "retention": {"days": 30, "default_days": 30, "max_days": 3650, "allow_forever": True},
    }
    changed = await world.client.patch(
        f"{API}/org/settings",
        json={"processing": {"review_mode": "always", "escalation": False}, "retention_days": None},
        headers=world.headers,
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["processing"]["review_mode"] == "always"
    assert changed.json()["processing"]["escalation"] is False
    assert changed.json()["retention"]["days"] is None
    async with admin_db.sessionmaker() as session:
        org = await session.get(Organization, world.org.id)
        assert org is not None
        assert org.settings == {"processing": {"review_mode": "always", "escalation": False}, "retention_days": None}
        audit = (
            await session.execute(
                select(AuditLogEntry).where(
                    AuditLogEntry.action == "org.settings_updated", AuditLogEntry.organization_id == world.org.id
                )
            )
        ).scalar_one()
        assert audit.meta == {
            "processing.review_mode": "always",
            "processing.escalation": False,
            "retention_days": None,
        }

    ninety = await world.client.patch(f"{API}/org/settings", json={"retention_days": 90}, headers=world.headers)
    assert ninety.json()["retention"]["days"] == 90
    assert (
        await world.client.patch(f"{API}/org/settings", json={"retention_days": 0}, headers=world.headers)
    ).status_code == 400
    unknown = await world.client.patch(
        f"{API}/org/settings", json={"processing": {"default_template": "nope"}}, headers=world.headers
    )
    assert unknown.status_code == 404
    auto = await world.client.patch(
        f"{API}/org/settings", json={"processing": {"default_template": "auto"}}, headers=world.headers
    )
    assert auto.json()["processing"]["default_template"] == "auto"

    # Auto-classification candidates (D-035): published keys only, repeats dropped; null means every template.
    picked = await world.client.patch(
        f"{API}/org/settings",
        json={"processing": {"classify_templates": ["receipt", "invoice", "receipt"]}},
        headers=world.headers,
    )
    assert picked.json()["processing"]["classify_templates"] == ["receipt", "invoice"]
    for bad, status in ((["nope"], 404), (["auto"], 404), ([], 400)):
        refused = await world.client.patch(
            f"{API}/org/settings", json={"processing": {"classify_templates": bad}}, headers=world.headers
        )
        assert refused.status_code == status, bad
    untouched = await world.client.patch(
        f"{API}/org/settings", json={"processing": {"review_mode": "auto"}}, headers=world.headers
    )
    assert untouched.json()["processing"]["classify_templates"] == ["receipt", "invoice"]
    every = await world.client.patch(
        f"{API}/org/settings", json={"processing": {"classify_templates": None}}, headers=world.headers
    )
    assert every.json()["processing"]["classify_templates"] is None
    async with admin_db.sessionmaker() as session:
        org = await session.get(Organization, world.org.id)
        assert org is not None
        assert "classify_templates" not in org.settings["processing"]

    reviewer = await join(world, make_client, admin_db, Role.REVIEWER)
    assert (await reviewer.get("/org/settings")).status_code == 200
    denied = await reviewer.client.patch(f"{API}/org/settings", json={"retention_days": 7}, headers=reviewer.headers)
    assert denied.status_code == 403


def test_retention_days_from_settings() -> None:
    assert retention.retention_days({}) == 30
    assert retention.retention_days({"retention_days": None}) is None
    assert retention.retention_days({"retention_days": 7}) == 7
    assert retention.retention_days({"retention_days": 99999}) == 3650
    assert retention.retention_days({"retention_days": "x"}) == 30
    assert retention.retention_days({"retention_days": True}) == 30


async def test_overview(make_client: ClientFactory, admin_db: Database, app_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.REVIEWER)
    done = await world.upload(case="born-digital", template="invoice")
    review = await world.upload(case="injected-instructions", template="invoice")
    await world.upload(case="born-digital", template="invoice")
    await process(world, app_db, done)
    await process(world, app_db, review)
    overview = (await world.get("/org/overview")).json()
    assert overview["review_queue"] == 1
    assert overview["in_progress"] == 1
    period = overview["period"]
    assert (period["documents"], period["auto_completed"], period["needs_review"], period["failed"]) == (2, 1, 1, 0)
    assert period["unlimited"] is True
    assert period["pages_used"] >= 2
    assert len(overview["trend"]) == 30
    assert overview["trend"][-1]["documents"] == 2
    assert overview["trend"][0]["documents"] == 0


async def test_templates_for_pickers(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.REVIEWER)
    listed = (await world.get("/templates")).json()
    invoice = next(item for item in listed if item["key"] == "invoice")
    assert invoice["built_in"] is True
    assert invoice["is_org_default"] is True
    assert invoice["versions"] == [invoice["version"]]
    detail = (await world.get("/templates/invoice")).json()
    assert detail["schema"]["type"] == "object"
    assert detail["definition"]["name"]
    assert (await world.get("/templates/nope")).status_code == 404


async def test_meta_reports_the_llm_setup(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    meta = (await world.client.get(f"{API}/meta")).json()
    assert meta["llm"] == {"fake": True, "escalate": False}  # no provider key in tests → Fake provider
    configured = llm_status(make_settings(), environ={"DOCEXTRACT_OPENAI_API_KEY": "sk-test"})
    assert configured.fake is False
    assert configured.escalate is True
    broken = llm_status(make_settings(llm_routing_file="/nonexistent/llm.yaml"), environ={})
    assert (broken.fake, broken.escalate) == (False, False)
    assert broken.problem


# ---- retention -----------------------------------------------------------------------------------------


async def test_retention_purges_files_and_data(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = freeze_clock(monkeypatch)
    clock.advance(days=-45)
    world = await make_world(make_client, admin_db)
    old = await world.upload(case="born-digital", template="invoice")
    await process(world, app_db, old)
    running = await world.upload(case="born-digital", template="invoice")  # still queued: never purged
    keep_forever = await make_world(make_client, admin_db, role=Role.ADMIN)
    kept = await keep_forever.upload(case="born-digital", template="invoice")
    await process(keep_forever, app_db, kept)
    await keep_forever.client.patch(f"{API}/org/settings", json={"retention_days": None}, headers=keep_forever.headers)
    clock.advance(days=45)
    assert (await login(world.client, world.user.email)).status_code == 200  # the old session expired
    recent = await world.upload(case="born-digital", template="invoice")
    await process(world, app_db, recent)

    store = world.app.state.blob_store
    purged = await retention.purge_expired(app_db, store, now=clock.now)
    assert purged >= 1
    row = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", old))
    assert row.purged_at == clock.now
    assert (row.storage_key, row.rendered_pages) == (None, 0)
    assert row.file_name == "born-digital.pdf"
    assert row.status == "completed"
    results = await pipelineutil.results_of(admin_db, row.id)
    assert all(result.data is None and result.validation is None for result in results.values())
    with pytest.raises(BlobNotFoundError):
        await store.get_bytes(original_key(world.org.id, row.id, "pdf"))
    with pytest.raises(BlobNotFoundError):
        await store.get_bytes(page_image_key(world.org.id, row.id, 1))
    for ext in (running, kept, recent):
        other = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", ext))
        assert other.purged_at is None, ext
        assert other.storage_key is not None, ext

    detail = (await world.get(f"/extractions/{old}")).json()
    assert detail["purged_at"] is not None
    assert detail["result"]["data"] is None
    assert (await world.get(f"/extractions/{old}/files")).json()["original"] is None
    assert (await world.get(f"/extractions/{old}/files")).json()["pages"] == []
    assert (await world.post(f"/extractions/{old}/rerun", json={"template": "invoice"})).status_code == 400
    key, _ = await apiutil.create_api_key(admin_db, world.org.id)
    api = await make_client(app=world.app)
    public = (await api.get(f"/v1/extractions/{old}", headers=apiutil.bearer(key))).json()
    assert public["purged_at"] is not None
    assert public["data"] is None
    assert await retention.purge_expired(app_db, store, now=clock.now) == 0  # nothing left to do


# ---- wire format (D-017) -------------------------------------------------------------------------------


def test_wire_round_trip() -> None:
    from docextract.extractions.wire import from_wire, search_text, to_wire
    from docextract.templates.definition import TemplateDefinition

    definition = TemplateDefinition.model_validate(
        {
            "name": "W",
            "document_type": "invoice",
            "fields": [
                {"key": "number", "type": "string"},
                {"key": "total", "type": "money"},
                {"key": "count", "type": "integer"},
                {"key": "rate", "type": "number"},
                {"key": "paid", "type": "boolean"},
                {"key": "vendor", "type": "object", "fields": [{"key": "name", "type": "string"}]},
                {
                    "key": "lines",
                    "type": "array",
                    "items": {"type": "object", "fields": [{"key": "amount", "type": "money"}]},
                },
                {"key": "scores", "type": "array", "items": {"type": "number"}},
            ],
        }
    )
    data = {
        "number": "A-1",
        "total": Decimal("1234567890123456789.10"),
        "count": 12345678901234567890,
        "rate": Decimal("1E+2"),
        "paid": True,
        "vendor": {"name": "Acme"},
        "lines": [{"amount": Decimal("-0.50")}, None],
        "scores": [Decimal("0.1"), 2],
        "extra": {"x": Decimal("9.90")},
    }
    wire = to_wire(definition, data)
    assert wire == {
        "number": "A-1",
        "total": "1234567890123456789.10",
        "count": "12345678901234567890",
        "rate": "100",
        "paid": True,
        "vendor": {"name": "Acme"},
        "lines": [{"amount": "-0.50"}, None],
        "scores": ["0.1", "2"],
        "extra": {"x": "9.90"},
    }
    back = from_wire(definition, {**wire, "rate": " 7 ", "number": "12", "total": "", "lines": [{"amount": "1e3"}]})
    assert back["total"] is None
    assert back["count"] == 12345678901234567890
    assert isinstance(back["count"], int)
    assert back["rate"] == Decimal("7")
    assert back["number"] == "12"  # strings stay strings
    assert back["lines"] == [{"amount": "1e3"}]  # no exponents from people: conform reports it
    assert back["scores"] == [Decimal("0.1"), Decimal("2")]
    assert from_wire(definition, ["not", "an", "object"]) == ["not", "an", "object"]
    assert (
        search_text("Invoice.PDF", definition, data)
        == "invoice.pdf a-1 1234567890123456789.10 12345678901234567890 100 acme"
    )
    assert search_text(None, None, None) == ""
