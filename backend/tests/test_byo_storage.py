"""An organization's own bucket (§8.3, M10): validated (option whitelist, SSRF guard, explicit credentials in cloud
mode), probed before saving, stored encrypted; new documents go there and every document is read, linked (through the
app), deleted and purged where it was written — also after switching back to the platform store. SeaweedFS plays the
customer's bucket; the platform store is local."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from sqlalchemy import select, update

from docextract import clock
from docextract.audit.models import AuditLogEntry
from docextract.db.engine import Database
from docextract.extractions import retention
from docextract.extractions.models import Extraction
from docextract.ids import decode_public_id, uuid7
from docextract.orgs.models import Organization
from docextract.storage.base import BlobNotFoundError, StorageUnavailableError
from docextract.storage.byo import ByoStorage, StorageConfigError, encrypt_options, open_byo, validate_byo
from docextract.storage.keys import original_key, page_image_key
from docextract.storage.models import StorageConfig

from . import apiutil, pipelineutil
from .authutil import ClientFactory
from .conftest import S3_BUCKET, S3_OPTIONS, make_settings, require_service
from .dashboardutil import World, make_world, process


def _byo_options() -> dict[str, str]:
    return dict(S3_OPTIONS)


async def _customer_bucket() -> ByoStorage:
    byo = ByoStorage(url=f"s3://{S3_BUCKET}/customer-{uuid.uuid4().hex[:10]}", options=_byo_options())
    try:
        await asyncio.wait_for(open_byo(byo).ping(), 5)
    except (StorageUnavailableError, TimeoutError) as exc:
        require_service("SeaweedFS (S3)", str(exc))
    return byo


async def _broken_document(admin_db: Database, world: World, broken: World, byo: ByoStorage) -> uuid.UUID:
    keyring = world.app.state.keyring
    config_id, extraction_id = uuid7(), uuid7()
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(
            StorageConfig(
                id=config_id,
                organization_id=broken.org.id,
                url=byo.url,
                options_enc=encrypt_options(keyring, config_id, {**byo.options, "secret_access_key": "revoked"}),
                verified_at=clock.utcnow(),
            )
        )
        await session.flush()
        await session.execute(
            update(Organization).where(Organization.id == broken.org.id).values(settings={"retention_days": 1})
        )
        session.add(
            Extraction(
                id=extraction_id,
                organization_id=broken.org.id,
                source="api",
                mode="live",
                template_key="invoice",
                status="completed",
                file_mime="application/pdf",
                file_size=4,
                storage_key=original_key(broken.org.id, extraction_id, "pdf"),
                storage_config_id=config_id,
                queued_at=clock.utcnow(),
            )
        )
    return extraction_id


async def _fetch(world: World, make_client: ClientFactory, url: str) -> object:
    client = await make_client(app=world.app)
    parts = urlsplit(url)
    return await client.get(f"{parts.path}?{parts.query}" if parts.query else parts.path)


# ---- validation (no network) ----------------------------------------------------------------------------


def test_validation_whitelists_options() -> None:
    selfhost, cloud = make_settings(), make_settings(deployment_mode="cloud", public_base_url="https://app.example.com")
    for forbidden in ("web_identity_token_file", "metadata_endpoint", "sts_endpoint", "container_credentials_full_uri"):
        with pytest.raises(StorageConfigError, match="not supported"):
            validate_byo("s3://bucket", {forbidden: "x"}, selfhost)
    with pytest.raises(StorageConfigError, match="not supported"):
        validate_byo("gs://bucket", {"service_account_path": "/etc/passwd"}, selfhost)
    with pytest.raises(StorageConfigError):
        validate_byo("file:///data", {}, selfhost)
    with pytest.raises(StorageConfigError, match="credentials go in options"):
        validate_byo("s3://key:secret@bucket", {}, selfhost)
    # Self-hosted: a LAN endpoint over http and ambient credentials are fine; metadata addresses never.
    assert validate_byo("s3://bucket/p", {"endpoint": "http://10.0.0.5:9000", "allow_http": True}, selfhost).options
    with pytest.raises(StorageConfigError, match="metadata"):
        validate_byo("s3://bucket", {"endpoint": "http://169.254.169.254"}, selfhost)
    # Cloud: explicit credentials, https, public endpoints, no client tweaks.
    with pytest.raises(StorageConfigError, match="own credentials"):
        validate_byo("s3://bucket", {"region": "eu-west-1"}, cloud)
    keys = {"access_key_id": "AKIA", "secret_access_key": "s"}
    with pytest.raises(StorageConfigError, match="https"):
        validate_byo("s3://bucket", {**keys, "endpoint": "http://storage.example.com"}, cloud)
    with pytest.raises(StorageConfigError, match="private"):
        validate_byo("s3://bucket", {**keys, "endpoint": "https://10.0.0.5"}, cloud)
    with pytest.raises(StorageConfigError, match="not supported"):
        validate_byo("s3://bucket", {**keys, "allow_http": True}, cloud)
    accepted = validate_byo("az://container/docs/", {"account_name": "acct", "sas_key": "sv=1"}, cloud)
    assert accepted.url == "az://container/docs"


# ---- the whole life of a document in a customer's bucket ------------------------------------------------


async def test_documents_live_in_the_organizations_bucket(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    byo = await _customer_bucket()
    customer = open_byo(byo)
    world = await make_world(make_client, admin_db, role="owner")
    initial = (await world.get("/org/storage")).json()
    assert (initial["byo"], initial["available"]) == (False, True)

    bad_key = await world.client.put(
        "/api/internal/org/storage",
        json={"url": byo.url, "options": {**byo.options, "web_identity_token_file": "/etc/passwd"}},
        headers=world.headers,
    )
    assert bad_key.status_code == 400
    wrong = await world.client.post(
        "/api/internal/org/storage/check",
        json={"url": byo.url, "options": {**byo.options, "secret_access_key": "wrong"}},
        headers=world.headers,
    )
    assert wrong.status_code == 200
    assert wrong.json()["ok"] is False
    saved = await world.client.put(
        "/api/internal/org/storage", json={"url": byo.url, "options": byo.options}, headers=world.headers
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["byo"] is True
    assert saved.json()["options"]["secret_access_key"] == "••••"
    assert saved.json()["options"]["access_key_id"] == S3_OPTIONS["access_key_id"]
    async with admin_db.sessionmaker() as session:
        config = (
            await session.execute(select(StorageConfig).where(StorageConfig.organization_id == world.org.id))
        ).scalar_one()
        assert S3_OPTIONS["secret_access_key"].encode() not in config.options_enc

    # A new document goes to the customer's bucket and is processed from there.
    public_id = await world.upload(case="born-digital", template="invoice")
    extraction_id = decode_public_id("ext", public_id)
    row = await pipelineutil.extraction_row(admin_db, extraction_id)
    assert row.storage_config_id == config.id
    assert await customer.get_bytes(original_key(world.org.id, extraction_id, "pdf"))
    with pytest.raises(BlobNotFoundError):
        await world.app.state.blob_store.get_bytes(original_key(world.org.id, extraction_id, "pdf"))
    await process(world, app_db, public_id, pipelineutil.fake_llm({"extract": ["born-digital"]}))
    assert await customer.get_bytes(page_image_key(world.org.id, extraction_id, 1))

    # Links go through the app and stream from the bucket.
    files = (await world.get(f"/extractions/{public_id}/files")).json()
    assert "/files/byo/" in files["original"]["url"]
    original = await _fetch(world, make_client, files["original"]["url"])
    assert original.status_code == 200  # type: ignore[attr-defined]
    assert original.headers["content-disposition"] == "attachment"  # type: ignore[attr-defined]
    assert original.content.startswith(b"%PDF")  # type: ignore[attr-defined]
    page = await _fetch(world, make_client, files["pages"][0]["url"])
    assert page.headers["content-type"] == "image/jpeg"  # type: ignore[attr-defined]
    tampered = await _fetch(world, make_client, files["pages"][0]["url"][:-3] + "abc")
    assert tampered.status_code == 404  # type: ignore[attr-defined]
    key, _ = await apiutil.create_api_key(admin_db, world.org.id)
    api = await make_client(app=world.app)
    redirect = await api.get(f"/v1/extractions/{public_id}/pages/1", headers=apiutil.bearer(key))
    assert redirect.status_code == 302
    assert "/files/byo/" in redirect.headers["location"]

    # Rotating the credentials of the same bucket keeps the documents readable; secrets sent back masked stay.
    rotated = await world.client.put(
        "/api/internal/org/storage",
        json={"url": byo.url, "options": {**byo.options, "secret_access_key": "••••"}},
        headers=world.headers,
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["verified_at"] != saved.json()["verified_at"]

    # Back to the platform store: new documents go there, the old one stays readable in the bucket.
    assert (await world.client.delete("/api/internal/org/storage", headers=world.headers)).status_code == 200
    after = (await world.get("/org/storage")).json()
    assert (after["byo"], after["documents_in_other_locations"]) == (False, 1)
    platform_doc = await world.upload(case="born-digital", template="invoice")
    platform_row = await pipelineutil.extraction_row(admin_db, decode_public_id("ext", platform_doc))
    assert platform_row.storage_config_id is None
    still = await _fetch(
        world, make_client, (await world.get(f"/extractions/{public_id}/files")).json()["original"]["url"]
    )
    assert still.status_code == 200  # type: ignore[attr-defined]

    # Deleting removes the files from the bucket they live in.
    assert (
        await world.client.delete(f"/api/internal/extractions/{public_id}", headers=world.headers)
    ).status_code == 200
    with pytest.raises(BlobNotFoundError):
        await customer.get_bytes(original_key(world.org.id, extraction_id, "pdf"))

    async with admin_db.sessionmaker() as session:
        actions = set(
            (
                await session.execute(select(AuditLogEntry.action).where(AuditLogEntry.organization_id == world.org.id))
            ).scalars()
        )
    assert {"storage.configured", "storage.credentials_updated", "storage.removed"} <= actions


async def test_retention_purges_the_bucket_and_skips_a_broken_one(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    byo = await _customer_bucket()
    customer = open_byo(byo)
    world = await make_world(make_client, admin_db, role="owner")
    saved = await world.client.put(
        "/api/internal/org/storage", json={"url": byo.url, "options": byo.options}, headers=world.headers
    )
    assert saved.status_code == 200, saved.text
    await world.client.patch("/api/internal/org/settings", json={"retention_days": 1}, headers=world.headers)
    public_id = await world.upload(case="born-digital", template="invoice")
    await process(world, app_db, public_id, pipelineutil.fake_llm({"extract": ["born-digital"]}))
    extraction_id = decode_public_id("ext", public_id)

    # Another organization whose bucket credentials stopped working, with a document due too.
    broken_world = await make_world(make_client, admin_db, role="owner")
    broken_id = await _broken_document(admin_db, world, broken_world, byo)

    later = clock.utcnow() + timedelta(days=2)
    assert await retention.purge_expired(app_db, world.app.state.stores, now=later) >= 1
    assert (await pipelineutil.extraction_row(admin_db, broken_id)).purged_at is None  # skipped, retried later
    with pytest.raises(BlobNotFoundError):
        await customer.get_bytes(page_image_key(world.org.id, extraction_id, 1))
    assert (await pipelineutil.extraction_row(admin_db, extraction_id)).purged_at is not None


async def test_byo_storage_follows_the_plan(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role="owner", billing_provider="fake")
    refused = await world.client.put(
        "/api/internal/org/storage",
        json={"url": "s3://bucket", "options": {"region": "eu-west-1"}},
        headers=world.headers,
    )
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "feature_not_in_plan"
    assert (await world.get("/org/storage")).json()["available"] is False
