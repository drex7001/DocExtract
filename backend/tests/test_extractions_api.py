"""Public API reads and actions (ARCHITECTURE.md §9, Appendix A.1-A.3): get / list / delete / approve /
pages, templates, usage, rate limits, and tenant isolation of every new table."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text, update

from docextract import jsonutil
from docextract.audit.models import AuditLogEntry
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.extractions.models import Extraction, ExtractionResult, IdempotencyKey
from docextract.ids import encode_public_id
from docextract.ratelimit import ValkeyRateLimiter
from docextract.storage import open_blob_store
from docextract.storage.keys import extraction_prefix

from .apiutil import ApiOrg, bearer, create_api_key, create_api_org, extraction_uuid, pdf_with_pages, upload
from .authutil import freeze_clock
from .conftest import VALKEY_URL, make_settings, require_service

ClientFactory = Callable[..., Awaitable[httpx.AsyncClient]]

INVOICE_DATA = """{
  "invoice_number": "INV-2026-0419", "invoice_date": "2026-09-14", "due_date": "2026-10-14", "currency": "USD",
  "vendor": {"name": "Acme Supplies Ltd", "tax_id": "123456789-7000", "address": "12 Main St"},
  "buyer": {"name": "Example Corp", "tax_id": null, "address": null},
  "line_items": [
    {"description": "A4 Paper 80gsm", "quantity": 10, "unit_price": 12.50, "amount": 125.00},
    {"description": "Delivery", "quantity": null, "unit_price": null, "amount": 15.00}
  ],
  "subtotal": 140.00, "discount_total": 0, "tax_total": 25.20, "total": 165.20
}"""


@pytest.fixture
async def org(admin_db: Database) -> ApiOrg:
    return await create_api_org(admin_db)


@pytest.fixture
async def client(make_client: ClientFactory, migrated_database: str) -> httpx.AsyncClient:
    return await make_client()


async def _create(client: httpx.AsyncClient, org: ApiOrg, **kwargs: Any) -> str:
    response = await upload(client, org.key, pdf_with_pages(kwargs.pop("pages", 2)), **kwargs)
    assert response.status_code == 202, response.text
    ext_id: str = response.json()["id"]
    return ext_id


async def _finish(
    admin_db: Database,
    org: ApiOrg,
    ext_id: str,
    *,
    status: str = "needs_review",
    data: str = INVOICE_DATA,
    kind: str = "validated",
    reasons: list[str] | None = None,
) -> None:
    """Pretend the pipeline (M4) ran: set the status and store a result."""
    extraction_id = extraction_uuid_from(ext_id)
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            update(Extraction)
            .where(Extraction.id == extraction_id)
            .values(
                status=status,
                completed_at=datetime.now(UTC),
                input_route="text",
                review_reasons=reasons or (["validation_failed"] if status == "needs_review" else []),
            )
        )
        session.add(
            ExtractionResult(
                organization_id=org.id,
                extraction_id=extraction_id,
                kind=kind,
                data=jsonutil.loads(data),
                validation={"passed": True, "checks": [{"rule": "lines_sum", "passed": True}], "missing_required": []},
                provider="fake",
                model="fake-1",
            )
        )


def extraction_uuid_from(ext_id: str) -> uuid.UUID:
    from docextract.ids import decode_public_id

    return decode_public_id("ext", ext_id)


# ---- GET ----------------------------------------------------------------------------------------------


async def test_get_queued_extraction(client: httpx.AsyncClient, org: ApiOrg) -> None:
    ext_id = await _create(client, org, fields={"metadata": '{"erp_batch": "B-771"}'})
    response = await client.get(f"/v1/extractions/{ext_id}", headers=org.auth)
    assert response.status_code == 200
    assert response.headers["retry-after"] == "3"
    assert response.headers["ratelimit-limit"] == "600"  # the polling bucket (D-014)
    body = response.json()
    assert body["id"] == ext_id
    assert body["status"] == "queued"
    assert body["template"] == {"key": "invoice", "version": 1}
    assert body["document"] == {"type": "invoice", "pages": 2, "input_route": None, "file_name": "invoice.pdf"}
    assert (body["data"], body["validation"]) == (None, None)
    assert body["review"] == {"required": False, "reasons": []}
    assert body["metadata"] == {"erp_batch": "B-771"}
    assert body["meta"] == {"provider": None, "model": None, "fallback": None, "schema_version": "1.0"}
    assert body["completed_at"] is None
    assert "error" not in body


async def test_get_result_keeps_money_exact(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    ext_id = await _create(client, org)
    await _finish(admin_db, org, ext_id)
    response = await client.get(f"/v1/extractions/{ext_id}", headers=org.auth)
    assert "retry-after" not in response.headers
    assert b'"unit_price":12.50' in response.content
    assert b'"total":165.20' in response.content
    body = jsonutil.loads(response.content)
    assert body["status"] == "needs_review"
    assert body["review"] == {"required": True, "reasons": ["validation_failed"]}
    assert body["meta"]["provider"] == "fake"
    assert body["validation"]["checks"] == [{"rule": "lines_sum", "passed": True}]

    # A corrected result wins over the validated one (A.1).
    await _finish(admin_db, org, ext_id, kind="corrected", data=INVOICE_DATA.replace("165.20", "165.21"))
    assert b'"total":165.21' in (await client.get(f"/v1/extractions/{ext_id}", headers=org.auth)).content


async def test_failed_extraction_has_an_error(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    ext_id = await _create(client, org)
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            update(Extraction)
            .where(Extraction.id == extraction_uuid_from(ext_id))
            .values(status="failed", failure_code="pdf_encrypted", failure_message="The PDF is password-protected.")
        )
    body = (await client.get(f"/v1/extractions/{ext_id}", headers=org.auth)).json()
    assert body["data"] is None
    assert body["error"] == {"code": "pdf_encrypted", "message": "The PDF is password-protected."}


async def test_other_organizations_see_nothing(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    ext_id = await _create(client, org)
    other = await create_api_org(admin_db)
    for method, path in (
        ("GET", f"/v1/extractions/{ext_id}"),
        ("DELETE", f"/v1/extractions/{ext_id}"),
        ("POST", f"/v1/extractions/{ext_id}/approve"),
        ("GET", f"/v1/extractions/{ext_id}/pages/1"),
    ):
        response = await client.request(method, path, headers=other.auth)
        assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found"), path
    listed = (await client.get("/v1/extractions", headers=other.auth)).json()
    assert ext_id not in [item["id"] for item in listed["data"]]
    for bad in ("ext_nope", "key_01JAB3XK9V0Q5W3N7T2H8R4M6P", encode_public_id("ext", uuid.uuid4())):
        assert (await client.get(f"/v1/extractions/{bad}", headers=org.auth)).status_code == 404


# ---- list ---------------------------------------------------------------------------------------------


async def test_list_paginates_newest_first_and_filters(client: httpx.AsyncClient, admin_db: Database) -> None:
    org = await create_api_org(admin_db)
    ids = [await _create(client, org) for _ in range(5)]
    await _finish(admin_db, org, ids[1], status="completed")
    auto_id = await _create(client, org, fields={"template": "auto"})

    first = (await client.get("/v1/extractions", params={"limit": 2}, headers=org.auth)).json()
    assert [item["id"] for item in first["data"]] == [auto_id, ids[4]]
    assert first["has_more"] is True
    seen = [item["id"] for item in first["data"]]
    cursor = first["next_cursor"]
    while cursor:
        page = (await client.get("/v1/extractions", params={"limit": 2, "cursor": cursor}, headers=org.auth)).json()
        seen += [item["id"] for item in page["data"]]
        cursor = page["next_cursor"]
    assert seen == [auto_id, *reversed(ids)]

    completed = (await client.get("/v1/extractions", params={"status": "completed"}, headers=org.auth)).json()
    assert [item["id"] for item in completed["data"]] == [ids[1]]
    assert completed["data"][0]["data"]["total"] == 165.2
    auto = (await client.get("/v1/extractions", params={"template": "auto"}, headers=org.auth)).json()
    assert [item["id"] for item in auto["data"]] == [auto_id]
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    later = (await client.get("/v1/extractions", params={"created_after": future}, headers=org.auth)).json()
    assert later == {"data": [], "has_more": False, "next_cursor": None}
    earlier = (await client.get("/v1/extractions", params={"created_before": future}, headers=org.auth)).json()
    assert len(earlier["data"]) == 6

    for params in ({"cursor": "garbage"}, {"status": "done"}, {"limit": 0}, {"limit": 101}):
        response = await client.get("/v1/extractions", params=params, headers=org.auth)
        assert (response.status_code, response.json()["error"]["code"]) == (400, "invalid_request"), params


# ---- delete -------------------------------------------------------------------------------------------


async def test_delete_purges_files_and_results(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    ext_id = await _create(client, org, fields={"metadata": '{"customer": "Jane"}'}, headers={"Idempotency-Key": "k1"})
    await _finish(admin_db, org, ext_id)
    extraction_id = extraction_uuid_from(ext_id)
    store = open_blob_store(make_settings())
    prefix = extraction_prefix(org.id, extraction_id)
    assert await store.delete_prefix(prefix + "nothing/") == 0

    response = await client.delete(f"/v1/extractions/{ext_id}", headers=org.auth)
    assert response.status_code == 200
    assert response.json() == {"id": ext_id, "deleted": True}
    assert await store.delete_prefix(prefix) == 0  # already gone
    assert (await client.get(f"/v1/extractions/{ext_id}", headers=org.auth)).status_code == 404
    assert (await client.delete(f"/v1/extractions/{ext_id}", headers=org.auth)).status_code == 404
    assert ext_id not in [i["id"] for i in (await client.get("/v1/extractions", headers=org.auth)).json()["data"]]

    async with admin_db.sessionmaker() as session:
        row = (await session.execute(select(Extraction).where(Extraction.id == extraction_id))).scalar_one()
        results = (
            await session.execute(select(ExtractionResult).where(ExtractionResult.extraction_id == extraction_id))
        ).all()
        keys = (
            await session.execute(select(IdempotencyKey).where(IdempotencyKey.extraction_id == extraction_id))
        ).all()
        audit = (
            (await session.execute(select(AuditLogEntry.action).where(AuditLogEntry.subject == ext_id))).scalars().all()
        )
    assert row.deleted_at is not None
    assert (row.page_count, row.billed_pages) == (2, 2)  # the tombstone keeps usage
    assert (row.file_name, row.meta_data, row.storage_key, row.file_sha256) == (None, {}, None, None)
    assert (results, keys) == ([], [])
    assert audit == ["extraction.deleted"]
    # The idempotency key is free again.
    again = await upload(client, org.key, pdf_with_pages(2), headers={"Idempotency-Key": "k1"})
    assert again.status_code == 202
    assert again.json()["id"] != ext_id


# ---- approve ------------------------------------------------------------------------------------------


async def test_approve_flow(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    ext_id = await _create(client, org)
    queued = await client.post(f"/v1/extractions/{ext_id}/approve", headers=org.auth)
    assert queued.status_code == 400
    assert queued.json()["error"]["status"] == "queued"

    await _finish(admin_db, org, ext_id)
    approved = await client.post(f"/v1/extractions/{ext_id}/approve", headers=org.auth)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    assert approved.json()["approved_at"] is not None
    again = await client.post(f"/v1/extractions/{ext_id}/approve", headers=org.auth)
    assert again.status_code == 200
    assert again.json()["approved_at"] == approved.json()["approved_at"]
    with_data = await client.post(
        f"/v1/extractions/{ext_id}/approve",
        content=b'{"data": {}}',
        headers={**org.auth, "Content-Type": "application/json"},
    )
    assert with_data.status_code == 400


async def test_approve_with_corrections(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    ext_id = await _create(client, org)
    await _finish(admin_db, org, ext_id)
    json_headers = {**org.auth, "Content-Type": "application/json"}

    wrong_shape = await client.post(
        f"/v1/extractions/{ext_id}/approve", content=b'{"data": {"total": "lots", "nope": 1}}', headers=json_headers
    )
    assert wrong_shape.status_code == 400
    assert wrong_shape.json()["error"]["details"] == ["nope: unknown field", "total: expected a number"]
    for bad in (b"not json", b"[1]", b'{"data": [1]}', b'{"data": {}, "extra": 1}'):
        response = await client.post(f"/v1/extractions/{ext_id}/approve", content=bad, headers=json_headers)
        assert response.status_code == 400, bad

    corrected = INVOICE_DATA.replace('"currency": "USD"', '"currency": " usd "').replace("165.20", "165.99")
    response = await client.post(
        f"/v1/extractions/{ext_id}/approve", content=b'{"data": ' + corrected.encode() + b"}", headers=json_headers
    )
    assert response.status_code == 200, response.text
    assert b'"total":165.99' in response.content
    body = jsonutil.loads(response.content)
    assert body["status"] == "approved"
    assert body["data"]["currency"] == "USD"  # normalized
    assert body["validation"]["passed"] is False  # 140.00 + 25.20 != 165.99 — the human decides
    assert [check["rule"] for check in body["validation"]["checks"] if not check["passed"]] == ["totals_add"]
    async with admin_db.sessionmaker() as session:
        kinds = (
            (
                await session.execute(
                    select(ExtractionResult.kind).where(ExtractionResult.extraction_id == extraction_uuid_from(ext_id))
                )
            )
            .scalars()
            .all()
        )
        audit = (await session.execute(select(AuditLogEntry).where(AuditLogEntry.subject == ext_id))).scalar_one()
    assert sorted(kinds) == ["corrected", "validated"]
    assert (audit.action, audit.meta, audit.actor_api_key_id) == (
        "extraction.approved",
        {"corrected": True},
        org.key_id,
    )


async def test_pages_are_404_until_the_pipeline_renders_them(client: httpx.AsyncClient, org: ApiOrg) -> None:
    ext_id = await _create(client, org)
    response = await client.get(f"/v1/extractions/{ext_id}/pages/1", headers=org.auth)
    assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found")
    assert (await client.get(f"/v1/extractions/{ext_id}/pages/0", headers=org.auth)).status_code == 400


# ---- scopes on reads ----------------------------------------------------------------------------------


async def test_scopes_per_endpoint(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    ext_id = await _create(client, org)
    write_only, _ = await create_api_key(admin_db, org.id, scopes=["extractions:write"])
    templates_only, _ = await create_api_key(admin_db, org.id, scopes=["templates:read"])
    cases = [
        (write_only, "GET", f"/v1/extractions/{ext_id}", "extractions:read"),
        (write_only, "GET", "/v1/extractions", "extractions:read"),
        (write_only, "GET", "/v1/usage", "extractions:read"),
        (templates_only, "DELETE", f"/v1/extractions/{ext_id}", "extractions:write"),
        (templates_only, "POST", f"/v1/extractions/{ext_id}/approve", "extractions:write"),
        (write_only, "GET", "/v1/templates", "templates:read"),
    ]
    for key, method, path, scope in cases:
        response = await client.request(method, path, headers=bearer(key))
        assert response.status_code == 403, path
        assert response.json()["error"] == {
            "code": "insufficient_scope",
            "message": f"This API key lacks the `{scope}` scope.",
            "required_scope": scope,
            "request_id": response.headers["x-request-id"],
        }
    assert (await client.get("/v1/templates", headers=bearer(templates_only))).status_code == 200


# ---- templates and usage ------------------------------------------------------------------------------


async def test_templates_endpoints(client: httpx.AsyncClient, org: ApiOrg) -> None:
    listed = (await client.get("/v1/templates", headers=org.auth)).json()
    invoice = next(item for item in listed["data"] if item["key"] == "invoice")
    assert invoice == {"key": "invoice", "name": "Invoice", "document_type": "invoice", "version": 1, "built_in": True}

    detail = await client.get("/v1/templates/invoice", headers=org.auth)
    body = detail.json()
    assert body["schema"]["type"] == "object"
    assert body["schema"]["properties"]["total"]["type"] == ["number", "null"]
    assert body["definition"]["name"] == "Invoice"
    assert b'"tolerance":0.02' in detail.content  # Decimals verbatim
    assert (await client.get("/v1/templates/invoice", params={"version": 1}, headers=org.auth)).status_code == 200
    for path, params in (("/v1/templates/invoice", {"version": 9}), ("/v1/templates/nope", {})):
        response = await client.get(path, params=params, headers=org.auth)
        assert (response.status_code, response.json()["error"]["code"]) == (404, "template_not_found")


async def test_usage_counts_live_pages_this_month(client: httpx.AsyncClient, admin_db: Database) -> None:
    org = await create_api_org(admin_db)
    test_key, _ = await create_api_key(admin_db, org.id, mode="test")
    await _create(client, org, pages=3)
    await _create(client, org, pages=2)
    assert (await upload(client, test_key, pdf_with_pages(4))).status_code == 202
    usage = (await client.get("/v1/usage", headers=org.auth)).json()
    assert usage["pages_used"] == 5
    assert usage["test_pages_today"] == 4
    assert usage["test_pages_daily_limit"] == 50
    assert (usage["unlimited"], usage["pages_included"], usage["credits_remaining"]) == (True, None, None)
    start = datetime.fromisoformat(usage["period_start"])
    assert (start.day, start.hour, start.tzinfo is not None) == (1, 0, True)


# ---- rate limits --------------------------------------------------------------------------------------


async def _exercise_limits(client: httpx.AsyncClient, org: ApiOrg) -> None:
    ext_id = await _create(client, org)  # 1 of 3 in the org bucket
    for remaining in (1, 0):
        response = await client.get("/v1/extractions", headers=org.auth)
        assert response.status_code == 200
        assert response.headers["ratelimit-limit"] == "3"
        assert response.headers["ratelimit-remaining"] == str(remaining)
    limited = await client.get("/v1/templates", headers=org.auth)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(limited.headers["retry-after"]) <= 60
    assert limited.headers["ratelimit-remaining"] == "0"
    # Polling has its own bucket and keeps working.
    poll = await client.get(f"/v1/extractions/{ext_id}", headers=org.auth)
    assert poll.status_code == 200
    assert poll.headers["ratelimit-limit"] == "5"


async def test_org_buckets_postgres(
    make_client: ClientFactory, admin_db: Database, migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze_clock(monkeypatch)  # a fixed-window boundary mid-test would reset the counter
    client = await make_client(make_settings(rate_limit_org_per_min=3, rate_limit_poll_per_min=5))
    await _exercise_limits(client, await create_api_org(admin_db))


async def test_org_buckets_valkey(
    make_client: ClientFactory, admin_db: Database, migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze_clock(monkeypatch)  # a fixed-window boundary mid-test would reset the counter
    probe = ValkeyRateLimiter(VALKEY_URL)
    try:
        await probe._client.ping()
    except Exception as exc:
        require_service("Valkey", str(exc))
    finally:
        await probe.close()
    settings = make_settings(
        rate_limit_backend="valkey", valkey_url=VALKEY_URL, rate_limit_org_per_min=3, rate_limit_poll_per_min=5
    )
    await _exercise_limits(await make_client(settings), await create_api_org(admin_db))


async def test_valkey_outage_fails_open(make_client: ClientFactory, admin_db: Database, migrated_database: str) -> None:
    settings = make_settings(rate_limit_backend="valkey", valkey_url="redis://127.0.0.1:1/0", rate_limit_org_per_min=1)
    client = await make_client(settings)
    org = await create_api_org(admin_db)
    for _ in range(3):
        assert (await client.get("/v1/templates", headers=org.auth)).status_code == 200


async def test_uploads_have_their_own_bucket(
    make_client: ClientFactory, admin_db: Database, migrated_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze_clock(monkeypatch)  # a fixed-window boundary mid-test would reset the counter
    client = await make_client(make_settings(rate_limit_uploads_per_min=2))
    org = await create_api_org(admin_db)
    assert [(await upload(client, org.key, pdf_with_pages(1))).status_code for _ in range(3)] == [202, 202, 429]
    assert (await client.get("/v1/extractions", headers=org.auth)).status_code == 200


async def test_unauthenticated_requests_are_limited_per_ip(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze_clock(monkeypatch)  # a fixed-window boundary mid-test would reset the counter
    statuses = [
        (await client.get("/v1/extractions", headers={"Authorization": f"Bearer dx_live_{n:032d}"})).status_code
        for n in range(21)
    ]
    assert statuses == [401] * 20 + [429]


# ---- tenant isolation of the new tables ----------------------------------------------------------------


async def test_new_tables_are_isolated_by_rls(client: httpx.AsyncClient, app_db: Database, admin_db: Database) -> None:
    org_a, org_b = await create_api_org(admin_db), await create_api_org(admin_db)
    for org in (org_a, org_b):
        ext_id = await _create(client, org, headers={"Idempotency-Key": f"rls-{org.id}"})
        await _finish(admin_db, org, ext_id)
    for table in ("extractions", "extraction_results", "idempotency_keys"):
        async with tenant_session(app_db, org_a.id) as session:
            orgs = set((await session.execute(text(f"SELECT DISTINCT organization_id FROM {table}"))).scalars())
        assert orgs == {org_a.id}, table
        async with app_db.sessionmaker() as session:  # no org set: nothing at all
            assert (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == 0, table


async def test_extraction_uuid_helper(client: httpx.AsyncClient, org: ApiOrg) -> None:
    response = await upload(client, org.key, pdf_with_pages(1))
    assert encode_public_id("ext", extraction_uuid(response)) == response.json()["id"]
