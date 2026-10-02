"""An organization's own LLM keys (ARCHITECTURE.md §10.3, M10): which providers it brings keys for, and the router it
gets (`Router.for_org`).

Keys are stored per provider type (`openai`, `anthropic`, `gemini`; `llm_credentials`, envelope-encrypted with the
context `llm_credentials.api_key_enc:<id>`) and apply to every llm.yaml provider instance of that type — same models,
same routes, the organization's key (and, for OpenAI, optionally its own base URL: a gateway or proxy speaking the same
API). They are used only while the organization's plan includes `byo_llm` (always self-hosted; the BYO-LLM add-on or
Enterprise in the cloud). `keys_only` — the organization's choice, or forced by the add-on — routes only through its
own keys: the platform's keys are never used for it, and a route none of its keys covers fails at once.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.billing.entitlements import Entitlements
from docextract.config import Settings
from docextract.llm.base import ExtractionProvider, ProviderSpec, Purpose
from docextract.llm.config import LLMConfig
from docextract.llm.egress import guarded_client
from docextract.llm.models import BYO_PROVIDERS, LlmCredential
from docextract.llm.providers import build_provider
from docextract.llm.router import OrgKeys, Router
from docextract.llm.runtime import LLMRuntime
from docextract.logs import get_logger
from docextract.orgs.models import Organization
from docextract.security.envelope import Keyring
from docextract.webhooks.ssrf import BlockedTargetError, parse_target

log = get_logger("docextract.llm.byo")

BASE_URL_PROVIDERS = frozenset({"openai"})


class CredentialError(ValueError):
    def __init__(self, message: str, field: str = "api_key") -> None:
        super().__init__(message)
        self.field = field


def credential_context(credential_id: uuid.UUID) -> str:
    return f"llm_credentials.api_key_enc:{credential_id}"


def keys_only_setting(settings: dict[str, Any] | None) -> bool:
    llm = (settings or {}).get("llm")
    return isinstance(llm, dict) and llm.get("keys_only") is True


def addon_forces_keys_only(ent: Entitlements) -> bool:
    """The BYO-LLM add-on discounts the price because the organization pays its own tokens (§14.2)."""
    return "byo_llm" in ent.addons


def base_url_allows_private(settings: Settings) -> bool:
    """Self-hosted organizations may use a gateway on their own network; cloud ones may not. Metadata and link-local
    addresses are refused either way."""
    return settings.deployment_mode != "cloud"


def check_base_url(provider: str, base_url: str | None, settings: Settings) -> str | None:
    if base_url is None or not base_url.strip():
        return None
    if provider not in BASE_URL_PROVIDERS:
        raise CredentialError(f"A base URL is only supported for {', '.join(sorted(BASE_URL_PROVIDERS))}.", "base_url")
    try:
        parse_target(base_url.strip(), allow_private=base_url_allows_private(settings))
    except BlockedTargetError as exc:
        raise CredentialError(f"The base URL {exc}.", "base_url") from None
    return base_url.strip().rstrip("/")


def spec_for(config: LLMConfig, provider_type: str) -> list[ProviderSpec]:
    """The llm.yaml provider instances of a type (BYO keys apply to each)."""
    return [spec for spec in config.providers.values() if spec.type == provider_type]


def probe_model(config: LLMConfig, provider_type: str) -> str | None:
    """A model of this provider type that a route uses (the key test calls it)."""
    names = {spec.name for spec in spec_for(config, provider_type)}
    purposes: tuple[Purpose, ...] = ("extract", "classify", "escalate")
    for purpose in purposes:
        for entry in config.declared_route(purpose):
            if entry.provider in names:
                return entry.model
    return None


def build_byo_provider(
    spec: ProviderSpec, api_key: str, base_url: str | None, *, allow_private: bool = False
) -> ExtractionProvider:
    """A provider with the organization's key. Its own `base_url` is reached only through the SSRF-guarded transport,
    re-checked at every connection (`llm.egress`); the provider's official endpoint needs no guard."""
    own_url = base_url is not None and base_url != spec.base_url
    return build_provider(
        ProviderSpec(
            name=spec.name, type=spec.type, api_key=api_key, base_url=base_url or spec.base_url, options=spec.options
        ),
        http_client=guarded_client(allow_private=allow_private) if own_url else None,
    )


@dataclass
class _Cached:
    verified_key: tuple[uuid.UUID, Any]
    providers: dict[str, ExtractionProvider]


class OrgKeyring:
    """Providers built with organizations' keys, cached per credential (and rebuilt when a key changes)."""

    def __init__(self, runtime: LLMRuntime, keyring: Keyring, *, allow_private: bool = False) -> None:
        self._runtime = runtime
        self._keyring = keyring
        self._allow_private = allow_private
        self._cache: dict[uuid.UUID, _Cached] = {}
        self._retired: list[ExtractionProvider] = []

    def _providers(self, credential: LlmCredential) -> dict[str, ExtractionProvider]:
        cached = self._cache.get(credential.id)
        if cached is not None and cached.verified_key == (credential.id, credential.verified_at):
            return cached.providers
        if cached is not None:
            self._retired.extend(cached.providers.values())  # closed with the runtime (a run may still use them)
        api_key = self._keyring.decrypt(credential.api_key_enc, context=credential_context(credential.id)).decode()
        providers = {
            spec.name: build_byo_provider(spec, api_key, credential.base_url, allow_private=self._allow_private)
            for spec in spec_for(self._runtime.config, credential.provider)
        }
        self._cache[credential.id] = _Cached((credential.id, credential.verified_at), providers)
        return providers

    async def org_keys(self, session: AsyncSession, org_id: uuid.UUID, ent: Entitlements) -> OrgKeys | None:
        """The organization's keys for one run (inside its tenant transaction); None: the platform's routes."""
        org_settings = (
            await session.execute(select(Organization.settings).where(Organization.id == org_id))
        ).scalar_one_or_none()
        allowed = ent.has("byo_llm")
        keys_only = (allowed and keys_only_setting(org_settings)) or addon_forces_keys_only(ent)
        credentials = (
            []
            if not allowed
            else (await session.execute(select(LlmCredential).where(LlmCredential.organization_id == org_id)))
            .scalars()
            .all()
        )
        if not credentials and not keys_only:
            return None
        providers: dict[str, ExtractionProvider] = {}
        for credential in credentials:
            if credential.provider in BYO_PROVIDERS:
                providers.update(self._providers(credential))
        return OrgKeys(providers=providers, keys_only=keys_only)

    async def router(self, session: AsyncSession, org_id: uuid.UUID, ent: Entitlements) -> Router:
        return self._runtime.router.for_org(await self.org_keys(session, org_id, ent))

    async def aclose(self) -> None:
        for cached in self._cache.values():
            self._retired.extend(cached.providers.values())
        self._cache.clear()
        for provider in self._retired:
            try:
                await provider.aclose()
            except Exception as exc:  # closing is best effort
                log.warning("byo_llm_provider_close_failed", provider=provider.name, error=str(exc))
        self._retired.clear()
