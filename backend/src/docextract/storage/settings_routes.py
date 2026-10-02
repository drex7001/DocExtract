"""Settings → Storage (`/api/internal/org/storage`; ARCHITECTURE.md §8.3, Appendix D; M10): an organization's own
bucket for new documents.

Enter the URL and credentials → the write/read/delete probe runs → the options are stored envelope-encrypted and new
documents go there. Documents already stored stay where they were written (they are not migrated). Saving the same URL
again replaces its credentials in place (rotation; secrets sent back as `••••` keep their stored value); another URL
starts a new configuration and retires the previous one; DELETE goes back to the platform store. Needs
`security:manage`; using a bucket needs the plan's `byo_storage` (Scale and Enterprise, D-037; unlimited self-hosted).
Audited without secrets.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip, require_permission
from docextract.auth.permissions import Permission
from docextract.auth.schemas import Done
from docextract.billing.entitlements import entitlements
from docextract.config import Settings
from docextract.errors import APIError
from docextract.extractions.models import Extraction
from docextract.ids import uuid7
from docextract.orgs.models import Organization
from docextract.security.envelope import Keyring
from docextract.storage.base import StorageUnavailableError
from docextract.storage.byo import (
    SECRET_KEYS,
    ByoStorage,
    StorageConfigError,
    check_endpoint,
    decrypt_options,
    encrypt_options,
    open_byo,
    shown_options,
    validate_byo,
)
from docextract.storage.models import StorageConfig

router = APIRouter(prefix="/org/storage", tags=["organizations"])

Manager = Annotated[OrgContext, Depends(require_permission(Permission.SECURITY_MANAGE))]
Reader = Annotated[OrgContext, Depends(require_permission(Permission.ORG_READ))]

PROBE_TIMEOUT_S = 30.0
MASK = "••••"


class StorageOut(BaseModel):
    byo: bool = Field(description="New documents go to the organization's own bucket (false: the platform store).")
    url: str | None
    options: dict[str, str] = Field(description="The bucket's options, secrets shown as `••••`.")
    verified_at: datetime | None
    documents_in_other_locations: int = Field(
        description="Documents kept in a location new documents no longer go to (they stay readable)."
    )
    available: bool = Field(description="The plan includes your own bucket (`byo_storage`).")
    deployment_mode: str


class StorageIn(BaseModel):
    url: str = Field(min_length=6, max_length=1024)
    options: dict[str, str | int | bool] = Field(default_factory=dict, max_length=32)


class StorageCheck(BaseModel):
    ok: bool
    message: str


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def _out(org: OrgContext, settings: Settings) -> StorageOut:
    keyring: Keyring | None = None
    async with org.session() as session:
        organization = await session.get(Organization, org.org_id)
        assert organization is not None
        config = (
            await session.get(StorageConfig, organization.storage_config_id) if organization.storage_config_id else None
        )
        elsewhere_filter = (
            Extraction.storage_config_id.is_distinct_from(organization.storage_config_id)
            if organization.storage_config_id is not None
            else Extraction.storage_config_id.is_not(None)
        )
        elsewhere = (
            await session.execute(
                select(func.count())
                .select_from(Extraction)
                .where(
                    Extraction.organization_id == org.org_id,
                    Extraction.storage_key.is_not(None),
                    Extraction.deleted_at.is_(None),
                    elsewhere_filter,
                )
            )
        ).scalar_one()
        available = (await entitlements(session, settings, org.org_id)).has("byo_storage")
    options: dict[str, str] = {}
    if config is not None:
        keyring = Keyring.from_settings(settings)
        options = shown_options(decrypt_options(keyring, config))
    return StorageOut(
        byo=config is not None,
        url=config.url if config else None,
        options=options,
        verified_at=config.verified_at if config else None,
        documents_in_other_locations=int(elsewhere),
        available=available,
        deployment_mode=settings.deployment_mode,
    )


async def _probe(byo: ByoStorage, settings: Settings) -> None:
    await check_endpoint(byo, settings)
    try:
        store = open_byo(byo)
    except Exception as exc:  # obstore rejects the configuration itself (bad option values)
        raise StorageConfigError(f"The bucket configuration was refused: {exc}", field="options") from exc
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_S):
            await store.healthcheck()
    except TimeoutError:
        raise StorageConfigError(f"The bucket did not answer within {PROBE_TIMEOUT_S:.0f} s.") from None
    except StorageUnavailableError as exc:
        raise StorageConfigError(f"Writing, reading back and deleting a test object failed: {exc}") from exc


def _config_error(exc: StorageConfigError) -> APIError:
    return APIError(400, "storage_check_failed", str(exc), field=exc.field)


async def _require_feature(org: OrgContext, settings: Settings) -> None:
    async with org.session() as session:
        (await entitlements(session, settings, org.org_id)).require("byo_storage")


@router.get("", operation_id="getOrgStorage")
async def get_org_storage(org: Reader, request: Request) -> StorageOut:
    return await _out(org, _settings(request))


@router.post("/check", operation_id="checkOrgStorage")
async def check_org_storage(body: StorageIn, request: Request, org: Manager) -> StorageCheck:
    """Run the probe without saving anything (the form's "Test connection")."""
    settings = _settings(request)
    await _require_feature(org, settings)
    try:
        await _probe(validate_byo(body.url, body.options, settings), settings)
    except StorageConfigError as exc:
        return StorageCheck(ok=False, message=str(exc))
    return StorageCheck(ok=True, message="Wrote, read back and deleted a test object.")


@router.put("", operation_id="setOrgStorage")
async def set_org_storage(body: StorageIn, request: Request, org: Manager) -> StorageOut:
    settings = _settings(request)
    keyring: Keyring = request.app.state.keyring
    await _require_feature(org, settings)
    async with org.session() as session:
        organization = await session.get(Organization, org.org_id)
        assert organization is not None
        current = (
            await session.get(StorageConfig, organization.storage_config_id) if organization.storage_config_id else None
        )
        stored = decrypt_options(keyring, current) if current is not None else {}
    options: dict[str, Any] = dict(body.options)
    same_bucket = current is not None and current.url == body.url.strip().rstrip("/")
    for key, value in list(options.items()):
        if value == MASK:  # a secret the form didn't change
            if not same_bucket or key not in stored or key not in SECRET_KEYS:
                raise APIError(400, "storage_check_failed", f"Enter `{key}` again.", field="options")
            options[key] = stored[key]
    try:
        byo = validate_byo(body.url, options, settings)
        await _probe(byo, settings)
    except StorageConfigError as exc:
        raise _config_error(exc) from None

    now = clock.utcnow()
    async with org.session() as session:
        organization = await session.get(Organization, org.org_id, with_for_update=True)
        assert organization is not None
        if same_bucket and current is not None and organization.storage_config_id == current.id:
            config = await session.get(StorageConfig, current.id, with_for_update=True)
            assert config is not None
            config.options_enc = encrypt_options(keyring, config.id, byo.options)
            config.verified_at = now  # new credentials: reopen the store everywhere
            action = "storage.credentials_updated"
        else:
            if organization.storage_config_id is not None:
                previous = await session.get(StorageConfig, organization.storage_config_id, with_for_update=True)
                if previous is not None:
                    previous.retired_at = now
            config_id = uuid7()
            session.add(
                StorageConfig(
                    id=config_id,
                    organization_id=org.org_id,
                    url=byo.url,
                    options_enc=encrypt_options(keyring, config_id, byo.options),
                    verified_at=now,
                    created_by=org.user_id,
                )
            )
            await session.flush()
            organization.storage_config_id = config_id
            action = "storage.configured"
        await record(
            session,
            action,
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=byo.url,
            meta={"options": sorted(byo.options)},
            ip=client_ip(request),
        )
    return await _out(org, settings)


@router.delete("", operation_id="removeOrgStorage")
async def remove_org_storage(request: Request, org: Manager) -> Done:
    """New documents go to the platform store again; documents in the bucket stay readable there."""
    async with org.session() as session:
        organization = await session.get(Organization, org.org_id, with_for_update=True)
        assert organization is not None
        if organization.storage_config_id is None:
            return Done()
        config = await session.get(StorageConfig, organization.storage_config_id, with_for_update=True)
        organization.storage_config_id = None
        if config is not None:
            config.retired_at = clock.utcnow()
        await record(
            session,
            "storage.removed",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=config.url if config else None,
            ip=client_ip(request),
        )
    return Done()
