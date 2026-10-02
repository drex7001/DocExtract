"""BlobStore (ARCHITECTURE.md §8): one contract suite run against the local filesystem and S3
(SeaweedFS from `make test-db`); GCS and Azure are constructed and presign offline with test
credentials; `/files/<token>` signing; settings validation; doctor probe; readiness."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import ValidationError

from docextract.config import Settings
from docextract.db.engine import Database
from docextract.doctor import DoctorContext, Status, check_storage
from docextract.ids import encode_public_id, uuid7
from docextract.middleware import content_security_policy
from docextract.plugins import PluginRegistry
from docextract.security.tokens import Signer
from docextract.storage import files_signer, open_blob_store, storage_image_origins
from docextract.storage.base import BlobNotFoundError, BlobStore, InvalidKeyError, StorageUnavailableError
from docextract.storage.keys import extraction_prefix, original_key, page_image_key, page_text_key
from docextract.storage.local_store import LocalBlobStore
from docextract.storage.obstore_store import ObjectBlobStore

from .authutil import freeze_clock
from .conftest import S3_BUCKET, S3_OPTIONS, TEST_SECRET, make_settings, require_service

ClientFactory = Callable[..., Awaitable[httpx.AsyncClient]]


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


class _Boom(Exception):
    pass


async def _failing_stream() -> AsyncIterator[bytes]:
    yield b"partial data"
    raise _Boom("client went away")


@dataclass
class StoreUnderTest:
    kind: str
    store: BlobStore
    settings: Settings  # an app built from these settings serves the same store


@pytest.fixture(params=["local", "s3"])
async def subject(request: pytest.FixtureRequest, tmp_path: Path) -> StoreUnderTest:
    if request.param == "local":
        settings = make_settings(storage_url=f"file://{tmp_path}/blobs")
    else:
        settings = make_settings(
            storage_url=f"s3://{S3_BUCKET}/run-{uuid.uuid4().hex}", storage_options_json=S3_OPTIONS
        )
    store = open_blob_store(settings)
    if request.param == "s3":
        try:
            await asyncio.wait_for(store.ping(), 5)
        except (StorageUnavailableError, TimeoutError) as exc:
            require_service("SeaweedFS (S3)", str(exc))
    return StoreUnderTest(request.param, store, settings)


async def _fetch(subject: StoreUnderTest, url: str, make_client: ClientFactory) -> httpx.Response:
    if subject.kind == "local":
        client = await make_client(subject.settings)
        return await client.get(url)
    async with httpx.AsyncClient() as client:
        return await client.get(url)


# ---- contract ------------------------------------------------------------------------------------


async def test_put_then_get_round_trip(subject: StoreUnderTest) -> None:
    store = subject.store
    parts = [b"%PDF-1.7\n", b"x" * 300_000, b"\n%%EOF"]
    result = await store.put_stream("org_a/ext_b/original.pdf", _chunks(*parts), "application/pdf")
    body = b"".join(parts)
    assert (result.key, result.size, result.sha256) == (
        "org_a/ext_b/original.pdf",
        len(body),
        hashlib.sha256(body).hexdigest(),
    )
    assert await store.get_bytes("org_a/ext_b/original.pdf") == body
    streamed = [chunk async for chunk in store.get_stream("org_a/ext_b/original.pdf")]
    assert b"".join(streamed) == body


async def test_put_replaces_and_missing_keys_raise(subject: StoreUnderTest) -> None:
    store = subject.store
    await store.put_stream("k/one.txt", _chunks(b"first"), "text/plain")
    await store.put_stream("k/one.txt", _chunks(b"second"), "text/plain")
    assert await store.get_bytes("k/one.txt") == b"second"
    with pytest.raises(BlobNotFoundError):
        await store.get_bytes("k/missing.txt")


async def test_failing_stream_propagates_and_leaves_nothing(subject: StoreUnderTest) -> None:
    store = subject.store
    with pytest.raises(_Boom):
        await store.put_stream("k/partial.pdf", _failing_stream(), "application/pdf")
    with pytest.raises(BlobNotFoundError):
        await store.get_bytes("k/partial.pdf")
    if isinstance(store, LocalBlobStore):
        assert list((store.root / "k").iterdir()) == []  # no temporary file left behind


async def test_delete_prefix_removes_only_that_prefix(subject: StoreUnderTest) -> None:
    store = subject.store
    for key in ("org_a/ext_1/original.pdf", "org_a/ext_1/pages/p001.jpg", "org_a/ext_1/text/p001.txt"):
        await store.put_stream(key, _chunks(b"data"), "application/octet-stream")
    await store.put_stream("org_a/ext_10/original.pdf", _chunks(b"keep"), "application/pdf")
    assert await store.delete_prefix("org_a/ext_1/") == 3
    assert await store.delete_prefix("org_a/ext_1/") == 0
    with pytest.raises(BlobNotFoundError):
        await store.get_bytes("org_a/ext_1/pages/p001.jpg")
    assert await store.get_bytes("org_a/ext_10/original.pdf") == b"keep"
    with pytest.raises(InvalidKeyError):
        await store.delete_prefix("org_a/ext_1")  # a prefix must end with "/"


@pytest.mark.parametrize("key", ["", "../etc/passwd", "/abs/key", "a//b", "a/../b", "a/b/", ".hidden/x", "a/b c"])
async def test_unsafe_keys_are_refused(subject: StoreUnderTest, key: str) -> None:
    with pytest.raises(InvalidKeyError):
        await subject.store.put_stream(key, _chunks(b"x"), "text/plain")


async def test_signed_url_serves_content_with_disposition(subject: StoreUnderTest, make_client: ClientFactory) -> None:
    store = subject.store
    await store.put_stream(
        "org_a/ext_2/original.pdf", _chunks(b"%PDF-1.7 body"), "application/pdf", content_disposition="attachment"
    )
    await store.put_stream("org_a/ext_2/pages/p001.jpg", _chunks(b"\xff\xd8\xff jpeg"), "image/jpeg")

    original = await _fetch(subject, await store.signed_get_url("org_a/ext_2/original.pdf"), make_client)
    assert original.status_code == 200
    assert original.content == b"%PDF-1.7 body"
    assert original.headers["content-type"] == "application/pdf"
    assert original.headers["content-disposition"] == "attachment"

    page = await _fetch(subject, await store.signed_get_url("org_a/ext_2/pages/p001.jpg", ttl_s=60), make_client)
    assert page.status_code == 200
    assert page.headers["content-type"] == "image/jpeg"
    assert "content-disposition" not in page.headers  # page images render inline in the review UI


async def test_healthcheck_and_ping(subject: StoreUnderTest) -> None:
    await subject.store.ping()
    await subject.store.healthcheck()


# ---- local backend specifics ---------------------------------------------------------------------


async def test_files_token_tamper_expiry_and_sandbox(
    tmp_path: Path, make_client: ClientFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = make_settings(storage_url=f"file://{tmp_path}")
    client = await make_client(settings)
    store = open_blob_store(settings)
    assert isinstance(store, LocalBlobStore)
    await store.put_stream("org_a/ext_3/original.png", _chunks(b"\x89PNG data"), "image/png")
    frozen = freeze_clock(monkeypatch)
    url = await store.signed_get_url("org_a/ext_3/original.png", ttl_s=300)
    assert url.startswith(f"{settings.public_origin}/files/")
    path = urlsplit(url).path

    ok = await client.get(path)
    assert ok.status_code == 200
    assert ok.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert ok.headers["cache-control"] == "private, max-age=300"
    assert ok.headers["x-content-type-options"] == "nosniff"

    tampered = path[:-3] + ("AAA" if not path.endswith("AAA") else "BBB")
    assert (await client.get(tampered)).status_code == 404
    other_purpose = Signer(TEST_SECRET, "oidc-state").sign({"k": "org_a/ext_3/original.png"}, timedelta(minutes=5))
    assert (await client.get(f"/files/{other_purpose}")).status_code == 404
    traversal = files_signer(settings).sign({"k": "../../etc/passwd"}, timedelta(minutes=5))
    assert (await client.get(f"/files/{traversal}")).status_code == 404

    frozen.advance(seconds=301)
    expired = await client.get(path)
    assert expired.status_code == 404
    assert expired.json()["error"]["code"] == "not_found"


async def test_invalid_file_tokens_are_rate_limited_per_ip(
    tmp_path: Path, make_client: ClientFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze_clock(monkeypatch)  # a fixed-window boundary mid-test would reset the counter
    client = await make_client(make_settings(storage_url=f"file://{tmp_path}"))
    statuses = [(await client.get(f"/files/not-a-token-{n}")).status_code for n in range(21)]
    assert statuses[:20] == [404] * 20
    assert statuses[20] == 429


async def test_files_route_is_404_for_object_stores(make_client: ClientFactory) -> None:
    settings = make_settings(storage_url=f"s3://{S3_BUCKET}/x", storage_options_json=S3_OPTIONS)
    client = await make_client(settings)
    token = files_signer(settings).sign({"k": "org_a/ext_1/original.pdf"}, timedelta(minutes=5))
    assert (await client.get(f"/files/{token}")).status_code == 404


async def test_local_store_reports_unwritable_root(tmp_path: Path) -> None:
    root = tmp_path / "file-not-dir"
    root.write_text("occupied")
    store = LocalBlobStore(root, signer=Signer(TEST_SECRET, "files"), public_origin="https://x")
    with pytest.raises(StorageUnavailableError):
        await store.ping()
    with pytest.raises(StorageUnavailableError):
        await store.healthcheck()


def test_key_layout() -> None:
    org, ext = uuid7(), uuid7()
    prefix = f"{encode_public_id('org', org)}/{encode_public_id('ext', ext)}/"
    assert extraction_prefix(org, ext) == prefix
    assert original_key(org, ext, "pdf") == prefix + "original.pdf"
    assert page_image_key(org, ext, 1) == prefix + "pages/p001.jpg"
    assert page_text_key(org, ext, 10) == prefix + "text/p010.txt"


# ---- S3 / GCS / Azure configuration --------------------------------------------------------------


async def test_s3_bad_credentials_are_unavailable() -> None:
    store = ObjectBlobStore(f"s3://{S3_BUCKET}/x", {**S3_OPTIONS, "secret_access_key": "wrong-secret", "timeout": "5s"})
    with pytest.raises(StorageUnavailableError):
        await asyncio.wait_for(store.healthcheck(), 30)


async def test_s3_presigns_with_the_public_endpoint() -> None:
    store = ObjectBlobStore(
        "s3://bucket/prefix",
        {**S3_OPTIONS, "endpoint": "http://seaweedfs:8333"},
        public_endpoint="http://localhost:8333",
    )
    url = urlsplit(await store.signed_get_url("org_a/ext_1/pages/p001.jpg"))
    assert (url.scheme, url.netloc, url.path) == ("http", "localhost:8333", "/bucket/prefix/org_a/ext_1/pages/p001.jpg")
    assert "X-Amz-Signature=" in url.query


def _gcs_service_account() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return json.dumps(
        {
            "type": "service_account",
            "project_id": "test",
            "private_key_id": "k1",
            "private_key": pem,
            "client_email": "dx@test.iam.gserviceaccount.com",
            "client_id": "1",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    )


async def test_gcs_store_presigns_offline() -> None:
    settings = make_settings(
        storage_url="gs://dx-bucket/pre", storage_options_json={"service_account_key": _gcs_service_account()}
    )
    store = open_blob_store(settings)
    assert isinstance(store, ObjectBlobStore)
    assert store.description == "gs://dx-bucket/pre"
    url = urlsplit(await asyncio.wait_for(store.signed_get_url("org_a/x.pdf"), 10))
    assert (url.netloc, url.path) == ("storage.googleapis.com", "/dx-bucket/pre/org_a/x.pdf")
    assert "X-Goog-Signature=" in url.query
    assert storage_image_origins(settings) == ["https://storage.googleapis.com"]


async def test_azure_store_presigns_offline() -> None:
    account_key = base64.b64encode(b"k" * 32).decode()
    settings = make_settings(
        storage_url="az://dx-container/pre",
        storage_options_json={"account_name": "dxaccount", "account_key": account_key},
    )
    store = open_blob_store(settings)
    url = urlsplit(await asyncio.wait_for(store.signed_get_url("org_a/x.pdf"), 10))
    assert (url.netloc, url.path) == ("dxaccount.blob.core.windows.net", "/dx-container/pre/org_a/x.pdf")
    assert "sig=" in url.query
    assert storage_image_origins(settings) == ["https://*.blob.core.windows.net"]


def test_image_origins_for_the_csp() -> None:
    assert storage_image_origins(make_settings()) == []  # local: /files on the app origin
    assert storage_image_origins(make_settings(storage_url="s3://b/p")) == ["https://*.amazonaws.com"]
    r2 = make_settings(storage_url="s3://b", storage_options_json={"endpoint": "https://acct.r2.example.com/x"})
    assert storage_image_origins(r2) == ["https://acct.r2.example.com"]
    public = make_settings(
        storage_url="s3://b", storage_options_json=S3_OPTIONS, storage_public_endpoint="http://localhost:8333/"
    )
    assert storage_image_origins(public) == ["http://localhost:8333"]
    assert "img-src 'self' data: blob: http://localhost:8333;" in content_security_policy(["http://localhost:8333"])


async def test_app_csp_allows_storage_images(make_client: ClientFactory) -> None:
    settings = make_settings(
        storage_url="s3://b", storage_options_json=S3_OPTIONS, storage_public_endpoint="http://localhost:8333"
    )
    client = await make_client(settings)
    csp = (await client.get("/healthz")).headers["content-security-policy"]
    assert "img-src 'self' data: blob: http://localhost:8333;" in csp


# ---- settings, doctor, readiness -----------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    ["file://relative/dir", "file:///", "http://bucket/x", "s3://", "s3://key:secret@bucket/x", "s3://b/x?region=1"],
)
def test_invalid_storage_urls_fail_fast(url: str) -> None:
    with pytest.raises(ValidationError, match="storage_url"):
        make_settings(storage_url=url)


def test_storage_options_accept_json_scalars() -> None:
    settings = make_settings(storage_url="s3://b", storage_options_json={"allow_http": True, "timeout": 30})
    assert settings.storage_options_json == {"allow_http": "true", "timeout": "30"}
    with pytest.raises(ValidationError):
        make_settings(storage_url="s3://b", storage_options_json={"nested": {"a": 1}})
    with pytest.raises(ValidationError, match="storage_public_endpoint"):
        make_settings(storage_public_endpoint="localhost:8333")


async def test_doctor_storage_probe(tmp_path: Path) -> None:
    good = make_settings(storage_url=f"file://{tmp_path}")
    result = await check_storage(DoctorContext(good, PluginRegistry(good)))
    assert result.status is Status.OK
    assert not any(path.is_file() for path in tmp_path.rglob("*"))  # the probe cleaned up after itself

    blocker = tmp_path / "occupied"
    blocker.write_text("not a directory")
    bad = make_settings(storage_url=f"file://{blocker}/data")
    result = await check_storage(DoctorContext(bad, PluginRegistry(bad)))
    assert result.status is Status.FAIL
    assert result.hint is not None


async def test_readyz_checks_storage(make_client: ClientFactory, migrated_database: str, tmp_path: Path) -> None:
    ok = await make_client(make_settings(storage_url=f"file://{tmp_path}"))
    assert (await ok.get("/readyz")).json() == {"status": "ok", "checks": {"database": "ok", "storage": "ok"}}

    (tmp_path / "occupied").write_text("a file where the storage directory should be")
    down = await make_client(make_settings(storage_url=f"file://{tmp_path}/occupied/data"))
    response = await down.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "storage": "unavailable"}


# ---- folder listing and the orphan sweep (M4, D-020) --------------------------------------------------


async def test_list_folders_walks_one_level(subject: StoreUnderTest) -> None:
    store = subject.store
    for key in ("org_a/ext_1/original.pdf", "org_a/ext_1/pages/p001.jpg", "org_a/ext_2/original.pdf", "org_b/x.txt"):
        await store.put_stream(key, _chunks(b"x"), "application/octet-stream")
    await store.healthcheck()  # the probe folder is hidden
    assert await store.list_folders("") == ["org_a/", "org_b/"]
    assert await store.list_folders("org_a/") == ["org_a/ext_1/", "org_a/ext_2/"]
    assert await store.list_folders("org_b/") == []
    assert await store.list_folders("org_missing/") == []
    with pytest.raises(InvalidKeyError):
        await store.list_folders("../")


def _uuid7_at(when_ms: int) -> uuid.UUID:
    random_bits = uuid.uuid4().int & ((1 << 74) - 1)
    value = (when_ms << 80) | (0x7 << 76) | ((random_bits >> 62) << 64) | (0b10 << 62) | (random_bits & ((1 << 62) - 1))
    return uuid.UUID(int=value)


async def test_the_orphan_sweep_removes_only_dead_old_folders(
    subject: StoreUnderTest, admin_db: Database, app_db: Database
) -> None:
    from datetime import UTC, datetime

    from docextract.extractions.models import Extraction
    from docextract.orgs.models import Organization
    from docextract.pipeline.sweep import sweep_orphans

    now = datetime.now(UTC)
    old_ms = int((now - timedelta(hours=2)).timestamp() * 1000)
    org_id = uuid7()
    live, deleted, missing = _uuid7_at(old_ms), _uuid7_at(old_ms), _uuid7_at(old_ms)
    young = uuid7()  # an upload still in flight: its row isn't committed yet
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Organization(id=org_id, name="Sweep", slug=f"sweep-{uuid.uuid4().hex[:10]}"))
        await session.flush()
        for extraction_id, deleted_at in ((live, None), (deleted, now)):
            session.add(
                Extraction(
                    id=extraction_id,
                    organization_id=org_id,
                    source="api",
                    mode="live",
                    template_key="invoice",
                    status="completed",
                    file_mime="application/pdf",
                    file_size=1,
                    queued_at=now,
                    created_at=now,
                    deleted_at=deleted_at,
                )
            )
    for extraction_id in (live, deleted, missing, young):
        await subject.store.put_stream(original_key(org_id, extraction_id, "pdf"), _chunks(b"%PDF"), "application/pdf")
        await subject.store.put_stream(page_image_key(org_id, extraction_id, 1), _chunks(b"jpg"), "image/jpeg")
    await subject.store.put_stream("unrelated/file.txt", _chunks(b"keep"), "text/plain")

    removed = await sweep_orphans(app_db, subject.store, now=now)
    assert removed == 4  # two objects each for the deleted and the missing extraction
    for extraction_id in (deleted, missing):
        with pytest.raises(BlobNotFoundError):
            await subject.store.get_bytes(original_key(org_id, extraction_id, "pdf"))
    for extraction_id in (live, young):
        assert await subject.store.get_bytes(original_key(org_id, extraction_id, "pdf")) == b"%PDF"
    assert await subject.store.get_bytes("unrelated/file.txt") == b"keep"
    # (SeaweedFS keeps empty "directories" listed; real S3 and the local store drop them. Either way a
    # second sweep finds nothing left to remove.)
    assert await sweep_orphans(app_db, subject.store, now=now) == 0


async def test_the_retention_purge_deletes_files_and_nulls_results(
    subject: StoreUnderTest, admin_db: Database, app_db: Database
) -> None:
    from datetime import UTC, datetime

    from sqlalchemy import select

    from docextract.extractions.models import Extraction, ExtractionResult
    from docextract.extractions.retention import purge_expired
    from docextract.orgs.models import Organization
    from docextract.security.envelope import Keyring
    from docextract.storage.byo import StoreResolver

    now = datetime.now(UTC)
    org_id = uuid7()
    due, young = uuid7(), uuid7()
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(
            Organization(
                id=org_id, name="Retention", slug=f"retention-{uuid.uuid4().hex[:10]}", settings={"retention_days": 7}
            )
        )
        await session.flush()
        for extraction_id, age in ((due, timedelta(days=8)), (young, timedelta(days=6))):
            session.add(
                Extraction(
                    id=extraction_id,
                    organization_id=org_id,
                    source="api",
                    mode="live",
                    template_key="invoice",
                    status="completed",
                    file_name="invoice.pdf",
                    file_mime="application/pdf",
                    file_size=4,
                    storage_key=original_key(org_id, extraction_id, "pdf"),
                    rendered_pages=1,
                    queued_at=now - age,
                    created_at=now - age,
                )
            )
            await session.flush()
            session.add(
                ExtractionResult(
                    organization_id=org_id,
                    extraction_id=extraction_id,
                    kind="validated",
                    data={"total": 1},
                    validation={"passed": True, "checks": []},
                    created_at=now - age,
                )
            )
    for extraction_id in (due, young):
        await subject.store.put_stream(original_key(org_id, extraction_id, "pdf"), _chunks(b"%PDF"), "application/pdf")
        await subject.store.put_stream(page_image_key(org_id, extraction_id, 1), _chunks(b"jpg"), "image/jpeg")

    settings = make_settings()
    stores = StoreResolver(subject.store, Keyring.from_settings(settings), settings)
    assert await purge_expired(app_db, stores, now=now) >= 1
    with pytest.raises(BlobNotFoundError):
        await subject.store.get_bytes(original_key(org_id, due, "pdf"))
    with pytest.raises(BlobNotFoundError):
        await subject.store.get_bytes(page_image_key(org_id, due, 1))
    assert await subject.store.get_bytes(original_key(org_id, young, "pdf")) == b"%PDF"
    async with admin_db.sessionmaker() as session:
        rows = {
            row.id: row
            for row in (await session.execute(select(Extraction).where(Extraction.organization_id == org_id))).scalars()
        }
        results = {
            row.extraction_id: row
            for row in (
                await session.execute(select(ExtractionResult).where(ExtractionResult.organization_id == org_id))
            ).scalars()
        }
    assert rows[due].purged_at == now
    assert (rows[due].storage_key, rows[due].rendered_pages, rows[due].file_name) == (None, 0, "invoice.pdf")
    assert (results[due].data, results[due].validation) == (None, None)
    assert rows[young].purged_at is None
    assert results[young].data == {"total": 1}
