"""`POST /v1/extractions` (ARCHITECTURE.md §9, Appendix A.2; D-014, D-016, D-020, D-026): streaming
upload into the BlobStore, sniffing, limits, form validation, idempotency, test-key cap and the
transactional enqueue."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from docextract import jsonutil
from docextract.db.engine import Database
from docextract.extractions.models import Extraction, IdempotencyKey
from docextract.extractions.upload import MAX_FILE_BYTES
from docextract.ids import encode_public_id
from docextract.storage import open_blob_store
from docextract.storage.keys import extraction_prefix

from .apiutil import (
    AVIF,
    HEIC,
    JPEG,
    WEBP,
    ApiOrg,
    create_api_key,
    create_api_org,
    encrypted_pdf,
    extraction_uuid,
    jobs_for,
    multipart,
    pdf_with_pages,
    png_bytes,
    upload,
)
from .authutil import freeze_clock
from .conftest import TEST_STORAGE_DIR, make_settings

ClientFactory = Callable[..., Awaitable[httpx.AsyncClient]]


@pytest.fixture
async def org(admin_db: Database) -> ApiOrg:
    return await create_api_org(admin_db)


@pytest.fixture
async def client(make_client: ClientFactory, migrated_database: str) -> httpx.AsyncClient:
    return await make_client()


async def _row(admin_db: Database, response: httpx.Response) -> Extraction:
    async with admin_db.sessionmaker() as session:
        return (
            await session.execute(select(Extraction).where(Extraction.id == extraction_uuid(response)))
        ).scalar_one()


async def _count(admin_db: Database, org: ApiOrg) -> int:
    async with admin_db.sessionmaker() as session:
        return int(
            (await session.execute(select(func.count()).where(Extraction.organization_id == org.id))).scalar_one()
        )


def _stored_files(org: ApiOrg) -> list[Path]:
    root = TEST_STORAGE_DIR / encode_public_id("org", org.id)
    return sorted(path for path in root.rglob("*") if path.is_file()) if root.exists() else []


# ---- the happy path ------------------------------------------------------------------------------


async def test_pdf_upload_stores_row_blob_and_job(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    content = pdf_with_pages(3)
    response = await upload(
        client,
        org.key,
        content,
        filename="../../acme\x00 0419.pdf",
        fields={"metadata": '{"erp_batch": "B-771", "amount": 12.50}'},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert body["id"].startswith("ext_")
    assert response.headers["location"] == f"/v1/extractions/{body['id']}"
    assert response.headers["ratelimit-limit"] == "30"  # the upload bucket is the tightest

    row = await _row(admin_db, response)
    assert (row.status, row.source, row.mode, row.template_key) == ("queued", "api", "live", "invoice")
    assert row.template_version_id is not None
    assert (row.page_count, row.billed_pages, row.file_mime, row.file_size) == (3, 3, "application/pdf", len(content))
    assert row.file_sha256 == hashlib.sha256(content).hexdigest()
    assert row.file_name == "acme 0419.pdf"  # no path, no control characters
    assert row.api_key_id == org.key_id
    assert row.meta_data == {"erp_batch": "B-771", "amount": Decimal("12.50")}
    assert jsonutil.dumps(row.meta_data["amount"]) == b"12.50"  # exact digits, never a float

    prefix = extraction_prefix(org.id, row.id)
    assert row.storage_key == f"{prefix}original.pdf"
    store = open_blob_store(make_settings())
    assert await store.get_bytes(row.storage_key) == content
    assert await jobs_for(admin_db, row.id) == [
        ("pipeline.process_extraction", {"org_id": str(org.id), "extraction_id": str(row.id)})
    ]


@pytest.mark.parametrize(
    ("content", "mime", "extension"),
    [
        (png_bytes(), "image/png", "png"),
        (JPEG, "image/jpeg", "jpg"),
        (WEBP, "image/webp", "webp"),
        (HEIC, "image/heic", "heic"),
    ],
)
async def test_images_are_one_page(
    client: httpx.AsyncClient, org: ApiOrg, admin_db: Database, content: bytes, mime: str, extension: str
) -> None:
    response = await upload(client, org.key, content, filename=f"receipt.{extension}", content_type=mime)
    assert response.status_code == 202, response.text
    row = await _row(admin_db, response)
    assert (row.file_mime, row.page_count, row.billed_pages) == (mime, 1, 1)
    assert row.storage_key is not None
    assert row.storage_key.endswith(f"/original.{extension}")


async def test_type_comes_from_the_bytes_not_the_name(
    client: httpx.AsyncClient, org: ApiOrg, admin_db: Database
) -> None:
    response = await upload(client, org.key, png_bytes(), filename="scan.pdf", content_type="application/pdf")
    assert response.status_code == 202
    row = await _row(admin_db, response)
    assert row.file_mime == "image/png"
    assert row.storage_key is not None
    assert row.storage_key.endswith("original.png")


@pytest.mark.parametrize(
    "content",
    [
        b"<html><script>alert(1)</script></html>",
        b"PK\x03\x04 zip archive",
        b"MZ\x90\x00 windows executable",
        AVIF,
        b"",
    ],
)
async def test_spoofed_and_unsupported_types_are_415(
    client: httpx.AsyncClient, org: ApiOrg, admin_db: Database, content: bytes
) -> None:
    response = await upload(client, org.key, content, filename="invoice.pdf", content_type="application/pdf")
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_file_type"
    assert await _count(admin_db, org) == 0
    assert _stored_files(org) == []


# ---- limits --------------------------------------------------------------------------------------


async def test_size_limit_is_20_mb(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    exactly = png_bytes() + b"\x00" * (MAX_FILE_BYTES - len(png_bytes()))
    accepted = await upload(client, org.key, exactly, filename="big.png", content_type="image/png")
    assert accepted.status_code == 202, accepted.text
    assert (await _row(admin_db, accepted)).file_size == MAX_FILE_BYTES

    rejected = await upload(client, org.key, exactly + b"\x00", filename="big.png", content_type="image/png")
    assert rejected.status_code == 413
    assert rejected.json()["error"]["code"] == "file_too_large"
    assert await _count(admin_db, org) == 1
    assert len(_stored_files(org)) == 2  # the accepted original + its attribute sidecar; nothing for the rejected one


async def test_page_limit_is_10(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    assert (await upload(client, org.key, pdf_with_pages(10))).status_code == 202
    response = await upload(client, org.key, pdf_with_pages(11))
    assert response.status_code == 422
    error = response.json()["error"]
    assert (error["code"], error["pages"], error["max_pages"]) == ("too_many_pages", 11, 10)
    assert await _count(admin_db, org) == 1
    assert len(_stored_files(org)) == 2  # the rejected 11-page file was deleted again


@pytest.mark.parametrize("content", [encrypted_pdf(), b"%PDF-1.7\nnot really a pdf\n%%EOF"])
async def test_unreadable_pdfs_are_accepted_with_one_page_reserved(
    client: httpx.AsyncClient, org: ApiOrg, admin_db: Database, content: bytes
) -> None:
    response = await upload(client, org.key, content)
    assert response.status_code == 202, response.text
    row = await _row(admin_db, response)
    assert (row.page_count, row.billed_pages, row.status) == (None, 1, "queued")  # the pipeline fails it (M4)


# ---- form validation -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "status", "code"),
    [
        ({"metadata": "not json"}, 400, "invalid_metadata"),
        ({"metadata": "[1, 2]"}, 400, "invalid_metadata"),
        ({"metadata": '{"a": NaN}'}, 400, "invalid_metadata"),
        ({"metadata": '{"x": "' + "a" * 4100 + '"}'}, 400, "invalid_metadata"),
        ({"webhook_url": "http://example.com/hook"}, 400, "invalid_webhook_url"),
        ({"webhook_url": "https://user:pw@example.com/hook"}, 400, "invalid_webhook_url"),
        ({"webhook_url": "https://example.com/hook"}, 400, "invalid_webhook_url"),  # no default endpoint (D-016)
        ({"template": "Invoice!"}, 400, "invalid_request"),
        ({"template_version": "0"}, 400, "invalid_request"),
        ({"template_version": "1"}, 400, "invalid_request"),  # needs an explicit template
        ({"template": "auto", "template_version": "1"}, 400, "invalid_request"),
        ({"template": "no_such_template"}, 404, "template_not_found"),
        ({"template": "invoice", "template_version": "999"}, 404, "template_not_found"),
        ({"surprise": "x"}, 400, "invalid_request"),
    ],
)
async def test_invalid_fields(
    client: httpx.AsyncClient, org: ApiOrg, admin_db: Database, fields: dict[str, str], status: int, code: str
) -> None:
    response = await upload(client, org.key, pdf_with_pages(1), fields=fields, file_first=True)
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code
    assert await _count(admin_db, org) == 0
    assert _stored_files(org) == []  # the file came first and was stored; the failure removed it (D-020)


async def test_malformed_requests(client: httpx.AsyncClient, org: ApiOrg) -> None:
    auth = {"Authorization": f"Bearer {org.key}"}
    not_multipart = await client.post("/v1/extractions", json={"file": "x"}, headers=auth)
    assert not_multipart.json()["error"]["code"] == "invalid_request"

    no_file_body, content_type = multipart([("template", None, None, b"invoice")])
    no_file = await client.post("/v1/extractions", content=no_file_body, headers={**auth, "Content-Type": content_type})
    assert no_file.json()["error"]["message"] == "The `file` field is required."

    not_a_file_part, content_type = multipart([("file", None, None, pdf_with_pages(1))])
    response = await client.post(
        "/v1/extractions", content=not_a_file_part, headers={**auth, "Content-Type": content_type}
    )
    assert "file part" in response.json()["error"]["message"]

    twice, content_type = multipart([("template", None, None, b"invoice"), ("template", None, None, b"invoice")])
    response = await client.post("/v1/extractions", content=twice, headers={**auth, "Content-Type": content_type})
    assert "more than once" in response.json()["error"]["message"]

    truncated, content_type = multipart([("file", "a.pdf", "application/pdf", pdf_with_pages(1))])
    response = await client.post(
        "/v1/extractions", content=truncated[:-40], headers={**auth, "Content-Type": content_type}
    )
    assert (response.status_code, response.json()["error"]["code"]) == (400, "invalid_request")

    bad_key = await upload(client, org.key, pdf_with_pages(1), headers={"Idempotency-Key": "has spaces"})
    assert bad_key.status_code == 400


async def test_template_selection(admin_db: Database, client: httpx.AsyncClient) -> None:
    plain = await create_api_org(admin_db)
    auto_by_default = await create_api_org(admin_db, settings={"processing": {"default_template": "auto"}})

    default = await _row(admin_db, await upload(client, plain.key, pdf_with_pages(1)))
    assert default.template_key == "invoice"
    assert default.template_version_id is not None

    auto = await _row(admin_db, await upload(client, plain.key, pdf_with_pages(1), fields={"template": "auto"}))
    assert (auto.template_key, auto.template_version_id) == ("auto", None)

    org_default = await _row(admin_db, await upload(client, auto_by_default.key, pdf_with_pages(1)))
    assert org_default.template_key == "auto"

    pinned = await upload(client, plain.key, pdf_with_pages(1), fields={"template": "invoice", "template_version": "1"})
    assert (await _row(admin_db, pinned)).template_version_id == default.template_version_id


async def test_storage_outage_is_503(
    make_client: ClientFactory, org: ApiOrg, tmp_path: Path, admin_db: Database
) -> None:
    (tmp_path / "occupied").write_text("a file where the storage directory should be")
    client = await make_client(make_settings(storage_url=f"file://{tmp_path}/occupied/data"))
    response = await upload(client, org.key, pdf_with_pages(1))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "storage_unavailable"
    assert await _count(admin_db, org) == 0


# ---- keys and scopes -----------------------------------------------------------------------------


async def test_keys_and_scopes(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    missing = await client.post("/v1/extractions")
    assert (missing.status_code, missing.json()["error"]["code"]) == (401, "invalid_api_key")

    revoked, _ = await create_api_key(admin_db, org.id, revoked=True)
    response = await upload(client, revoked, pdf_with_pages(1))
    assert (response.status_code, response.json()["error"]["code"]) == (403, "key_revoked")

    read_only, _ = await create_api_key(admin_db, org.id, scopes=["extractions:read"])
    response = await upload(client, read_only, pdf_with_pages(1))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "insufficient_scope"
    assert response.json()["error"]["required_scope"] == "extractions:write"
    assert await _count(admin_db, org) == 0


# ---- test keys -----------------------------------------------------------------------------------


async def test_test_keys_are_never_billed_and_capped_per_org(
    client: httpx.AsyncClient, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = freeze_clock(monkeypatch)
    org_a, org_b = await create_api_org(admin_db), await create_api_org(admin_db)
    test_a, _ = await create_api_key(admin_db, org_a.id, mode="test")
    other_test_a, _ = await create_api_key(admin_db, org_a.id, mode="test")
    test_b, _ = await create_api_key(admin_db, org_b.id, mode="test")

    for _ in range(4):
        response = await upload(client, test_a, pdf_with_pages(10))
        assert response.status_code == 202
    row = await _row(admin_db, response)
    assert (row.mode, row.billed_pages, row.page_count) == ("test", 0, 10)

    tenth_page = await upload(client, other_test_a, pdf_with_pages(10))  # the cap is per org, not per key
    assert tenth_page.status_code == 202
    over = await upload(client, test_a, pdf_with_pages(1))
    assert over.status_code == 403
    assert over.json()["error"]["code"] == "test_key_limit_reached"
    assert over.json()["error"]["pages_used_today"] == 50
    assert (await upload(client, org_a.key, pdf_with_pages(1))).status_code == 202  # live keys are unaffected
    assert (await upload(client, test_b, pdf_with_pages(10))).status_code == 202  # other orgs too

    frozen.advance(days=1)
    assert (await upload(client, test_a, pdf_with_pages(1))).status_code == 202


# ---- idempotency ---------------------------------------------------------------------------------


async def test_idempotent_replay_and_conflict(client: httpx.AsyncClient, org: ApiOrg, admin_db: Database) -> None:
    key = {"Idempotency-Key": "upload-0419"}
    content = pdf_with_pages(2)
    first = await upload(client, org.key, content, headers=key)
    assert first.status_code == 202
    assert "idempotent-replayed" not in first.headers

    replay = await upload(client, org.key, content, headers=key)
    assert replay.status_code == 202
    assert replay.json() == first.json()
    assert replay.headers["idempotent-replayed"] == "true"

    conflict = await upload(client, org.key, pdf_with_pages(3), headers=key)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"

    assert await _count(admin_db, org) == 1
    assert len(_stored_files(org)) == 2  # one original + sidecar; replays and conflicts stored nothing
    assert len(await jobs_for(admin_db, extraction_uuid(first))) == 1

    other_org = await create_api_org(admin_db)
    elsewhere = await upload(client, other_org.key, content, headers=key)  # keys are per organization
    assert elsewhere.status_code == 202
    assert elsewhere.json()["id"] != first.json()["id"]


async def test_idempotency_keys_expire_after_24_hours(
    client: httpx.AsyncClient, org: ApiOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = freeze_clock(monkeypatch)
    key = {"Idempotency-Key": "daily-batch"}
    first = await upload(client, org.key, pdf_with_pages(1), headers=key)
    frozen.advance(hours=23, minutes=59)
    assert (await upload(client, org.key, pdf_with_pages(1), headers=key)).json()["id"] == first.json()["id"]
    frozen.advance(minutes=2)
    later = await upload(client, org.key, pdf_with_pages(1), headers=key)
    assert later.status_code == 202, later.text
    assert later.json()["id"] != first.json()["id"]


async def test_concurrent_duplicates_create_one_extraction(
    client: httpx.AsyncClient, org: ApiOrg, admin_db: Database
) -> None:
    content = pdf_with_pages(1)
    responses = await asyncio.gather(
        *(upload(client, org.key, content, headers={"Idempotency-Key": "race"}) for _ in range(4))
    )
    assert [response.status_code for response in responses] == [202] * 4
    assert len({response.json()["id"] for response in responses}) == 1
    assert await _count(admin_db, org) == 1
    assert len(_stored_files(org)) == 2  # the losers' blobs were removed
    async with admin_db.sessionmaker() as session:
        assert (
            await session.execute(select(func.count()).where(IdempotencyKey.organization_id == org.id))
        ).scalar_one() == 1


# ---- atomicity -----------------------------------------------------------------------------------


async def test_no_row_and_no_blob_when_the_enqueue_fails(
    make_client: ClientFactory, org: ApiOrg, admin_db: Database, migrated_database: str
) -> None:
    from docextract.app import create_app

    app = create_app(make_settings())

    async def broken_defer(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("queue unavailable")

    app.state.job_queue.defer_in_tx = broken_defer
    client = await make_client(app=app)
    response = await upload(client, org.key, pdf_with_pages(1))
    assert response.status_code == 500
    assert await _count(admin_db, org) == 0
    assert _stored_files(org) == []


async def test_credit_reservation_happens_before_the_row(
    client: httpx.AsyncClient, org: ApiOrg, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from docextract.billing.credits import InsufficientCreditsError, NoopCredits

    async def refuse(self: NoopCredits, session: Any, *, org_id: Any, extraction_id: Any, pages: int) -> None:
        raise InsufficientCreditsError(pages, 1)

    monkeypatch.setattr(NoopCredits, "reserve", refuse)
    response = await upload(client, org.key, pdf_with_pages(3))
    assert response.status_code == 402
    error = response.json()["error"]
    assert (error["code"], error["pages_required"], error["pages_remaining"]) == ("insufficient_credits", 3, 1)
    assert await _count(admin_db, org) == 0
    assert _stored_files(org) == []


def test_expired_key_window_matches_the_spec() -> None:
    from docextract.extractions.service import IDEMPOTENCY_TTL

    assert timedelta(hours=24) == IDEMPOTENCY_TTL
