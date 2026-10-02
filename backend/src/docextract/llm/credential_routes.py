"""Settings → LLM keys (`/api/internal/org/llm-keys`; ARCHITECTURE.md §10.3, Appendix D; M10): an organization's own
OpenAI / Anthropic / Gemini keys and whether to use only them.

A key is saved only after a test call with it succeeded (one tiny request to a model the routes use), stored
envelope-encrypted, and shown back as its last four characters. Needs `security:manage`. Keys can be saved on any
plan (so an organization can add them before turning on the BYO-LLM add-on) but are *used* only while the plan
includes `byo_llm` (always self-hosted; the add-on or Enterprise in the cloud). With the add-on, "only our keys" is
always on: the discount exists because the organization pays its own tokens. Audited without the key.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip, require_permission
from docextract.auth.permissions import Permission
from docextract.auth.schemas import Done
from docextract.billing.entitlements import entitlements
from docextract.config import Settings
from docextract.errors import APIError
from docextract.ids import uuid7
from docextract.llm.base import ProviderError
from docextract.llm.byo import (
    CredentialError,
    addon_forces_keys_only,
    base_url_allows_private,
    build_byo_provider,
    check_base_url,
    credential_context,
    keys_only_setting,
    probe_model,
    spec_for,
)
from docextract.llm.config import LLMConfig, LLMConfigError, load_llm_config
from docextract.llm.models import LlmCredential
from docextract.orgs.models import Organization
from docextract.security.envelope import Keyring

router = APIRouter(prefix="/org/llm-keys", tags=["organizations"])

Manager = Annotated[OrgContext, Depends(require_permission(Permission.SECURITY_MANAGE))]
Reader = Annotated[OrgContext, Depends(require_permission(Permission.ORG_READ))]
ProviderType = Literal["openai", "anthropic", "gemini"]

PROBE_TIMEOUT_S = 30.0


class LlmKeyOut(BaseModel):
    provider: ProviderType
    key_hint: str = Field(description="The key's last four characters.")
    base_url: str | None
    verified_at: datetime


class LlmKeysOut(BaseModel):
    keys: list[LlmKeyOut]
    keys_only: bool = Field(description="Only the organization's own keys are used (never the platform's).")
    keys_only_forced: bool = Field(description="The BYO-LLM add-on keeps `keys_only` on.")
    available: bool = Field(description="The plan includes your own LLM keys (`byo_llm`): saved keys are used.")
    providers: list[ProviderType] = Field(description="Provider types the instance's routes use.")


class LlmKeyIn(BaseModel):
    api_key: str = Field(min_length=8, max_length=512)
    base_url: str | None = Field(default=None, max_length=512, description="OpenAI only: a compatible gateway.")


class LlmKeysSettingsIn(BaseModel):
    keys_only: bool


def _config(request: Request) -> LLMConfig:
    """The routing configuration (providers and models), loaded once per app."""
    config: LLMConfig | None = getattr(request.app.state, "llm_config", None)
    if config is None:
        settings: Settings = request.app.state.settings
        try:
            config = load_llm_config(settings)
        except LLMConfigError as exc:
            raise APIError(503, "llm_not_configured", f"The LLM configuration is invalid: {exc}") from None
        request.app.state.llm_config = config
    return config


def _providers(config: LLMConfig) -> list[ProviderType]:
    candidates: tuple[ProviderType, ...] = ("openai", "anthropic", "gemini")
    return [provider for provider in candidates if spec_for(config, provider) and probe_model(config, provider)]


async def _out(org: OrgContext, request: Request) -> LlmKeysOut:
    settings: Settings = request.app.state.settings
    async with org.session() as session:
        rows = (
            (
                await session.execute(
                    select(LlmCredential)
                    .where(LlmCredential.organization_id == org.org_id)
                    .order_by(LlmCredential.provider)
                )
            )
            .scalars()
            .all()
        )
        organization = await session.get(Organization, org.org_id)
        assert organization is not None
        ent = await entitlements(session, settings, org.org_id)
    forced = addon_forces_keys_only(ent)
    return LlmKeysOut(
        keys=[
            LlmKeyOut(
                provider=row.provider,  # type: ignore[arg-type]
                key_hint=row.key_hint,
                base_url=row.base_url,
                verified_at=row.verified_at,
            )
            for row in rows
        ],
        keys_only=forced or keys_only_setting(organization.settings),
        keys_only_forced=forced,
        available=ent.has("byo_llm"),
        providers=_providers(_config(request)),
    )


async def probe_key(
    config: LLMConfig, provider: str, api_key: str, base_url: str | None, *, allow_private: bool = False
) -> None:
    """One tiny call with the key; raises CredentialError when it doesn't work."""
    model = probe_model(config, provider)
    specs = spec_for(config, provider)
    if model is None or not specs:
        raise CredentialError(f"This instance's routes don't use {provider}.", "provider")
    client = build_byo_provider(specs[0], api_key, base_url, allow_private=allow_private)
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_S):
            await client.ping(model)
    except TimeoutError:
        raise CredentialError(f"{provider} did not answer within {PROBE_TIMEOUT_S:.0f} s.") from None
    except ProviderError as exc:
        raise CredentialError(f"{provider} refused the key ({exc.error_class}): {exc.message[:200]}") from None
    finally:
        await client.aclose()


@router.get("", operation_id="getLlmKeys")
async def get_llm_keys(org: Reader, request: Request) -> LlmKeysOut:
    return await _out(org, request)


@router.put("/{provider}", operation_id="setLlmKey")
async def set_llm_key(provider: ProviderType, body: LlmKeyIn, request: Request, org: Manager) -> LlmKeysOut:
    settings: Settings = request.app.state.settings
    keyring: Keyring = request.app.state.keyring
    api_key = body.api_key.strip()
    try:
        base_url = check_base_url(provider, body.base_url, settings)
        await probe_key(_config(request), provider, api_key, base_url, allow_private=base_url_allows_private(settings))
    except CredentialError as exc:
        raise APIError(400, "llm_key_check_failed", str(exc), field=exc.field) from None
    now = clock.utcnow()
    async with org.session() as session:
        row = (
            await session.execute(
                select(LlmCredential)
                .where(LlmCredential.organization_id == org.org_id, LlmCredential.provider == provider)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if row is None:
            row = LlmCredential(
                id=uuid7(), organization_id=org.org_id, provider=provider, created_by=org.user_id, api_key_enc=b""
            )
            session.add(row)
        row.api_key_enc = keyring.encrypt(api_key.encode(), context=credential_context(row.id))
        row.key_hint = api_key[-4:]
        row.base_url = base_url
        row.verified_at = now
        await record(
            session,
            "llm_key.saved",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=provider,
            meta={"base_url": base_url} if base_url else None,
            ip=client_ip(request),
        )
    return await _out(org, request)


@router.delete("/{provider}", operation_id="removeLlmKey")
async def remove_llm_key(provider: ProviderType, request: Request, org: Manager) -> Done:
    async with org.session() as session:
        row = (
            await session.execute(
                select(LlmCredential).where(
                    LlmCredential.organization_id == org.org_id, LlmCredential.provider == provider
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise APIError(404, "not_found", "No key for that provider.")
        await session.delete(row)
        await record(
            session,
            "llm_key.removed",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=provider,
            ip=client_ip(request),
        )
    return Done()


@router.patch("", operation_id="updateLlmKeySettings")
async def update_llm_key_settings(body: LlmKeysSettingsIn, request: Request, org: Manager) -> LlmKeysOut:
    settings: Settings = request.app.state.settings
    async with org.session() as session:
        if body.keys_only:
            (await entitlements(session, settings, org.org_id)).require("byo_llm")
        organization = await session.get(Organization, org.org_id, with_for_update=True)
        assert organization is not None
        if keys_only_setting(organization.settings) != body.keys_only:
            stored = dict(organization.settings or {})
            stored["llm"] = {**dict(stored.get("llm") or {}), "keys_only": body.keys_only}
            organization.settings = stored
            await record(
                session,
                "llm_keys.settings_updated",
                organization_id=org.org_id,
                actor_user_id=org.user_id,
                meta={"keys_only": body.keys_only},
                ip=client_ip(request),
            )
    return await _out(org, request)
