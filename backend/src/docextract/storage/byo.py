"""Per-organization storage (ARCHITECTURE.md §8.3, M10): an organization's own bucket, and the resolver that gives every
caller the store a document lives in.

**Configuration.** A BYO bucket is an `s3://`, `gs://` or `az://` URL plus backend options, checked here before the
write/read/delete probe: only the options below are accepted — never ones that read local files (`*_file`, `*_path`),
point credential lookups elsewhere (`metadata_endpoint`, `sts_endpoint`, `msi_endpoint`) or select ambient platform
credentials. Custom endpoints go through the webhook SSRF guard: cloud-metadata and link-local addresses are always
refused; in cloud mode the endpoint must also be `https://` on public addresses and credentials must be explicit, so
the platform's own (ambient) credentials are never used for a customer's bucket. A self-hosted instance may use
private endpoints, plain `http://` (`allow_http`) and ambient credentials. (obstore resolves the endpoint itself: the
check runs when a store is opened, not per request — documented in docs-site/storage.md.)

**Resolution.** New documents go to the organization's current bucket (`organizations.storage_config_id`); every
document is read, linked and deleted where it was written (`extractions.storage_config_id`; NULL = the platform store).
Opened stores are cached per configuration and its `verified_at`, so updated credentials take effect at once.

**Links.** A browser can't reach a customer's private bucket through our CSP, so signed links to BYO objects point at
the app (`/files/byo/<token>`, five minutes, content type and disposition in the signed token) and stream from it.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.config import Settings
from docextract.orgs.models import Organization
from docextract.security.envelope import Keyring
from docextract.security.tokens import Signer
from docextract.storage.base import DEFAULT_SIGNED_URL_TTL_S, BlobStore, StorageUnavailableError, validate_key
from docextract.storage.models import StorageConfig
from docextract.storage.obstore_store import ObjectBlobStore
from docextract.webhooks.ssrf import BlockedTargetError, checked_addresses, parse_target, resolve

BYO_FILES_ROUTE = "/files/byo"
Scheme = Literal["s3", "gs", "az"]

# Accepted options per backend, and which of them are secret (never shown back).
_CONFIG_KEYS: dict[str, frozenset[str]] = {
    "s3": frozenset(
        {
            "access_key_id",
            "secret_access_key",
            "session_token",
            "region",
            "endpoint",
            "virtual_hosted_style_request",
            "server_side_encryption",
            "sse_kms_key_id",
            "sse_bucket_key_enabled",
            "request_payer",
            "checksum_algorithm",
            "disable_tagging",
            "unsigned_payload",
        }
    ),
    "gs": frozenset({"service_account_key", "base_url"}),
    "az": frozenset(
        {
            "account_name",
            "account_key",
            "sas_key",
            "client_id",
            "client_secret",
            "tenant_id",
            "endpoint",
            "disable_tagging",
        }
    ),
}
_CLIENT_KEYS = frozenset({"timeout", "connect_timeout"})
_SELFHOST_ONLY_KEYS = frozenset({"allow_http", "allow_invalid_certificates", "use_emulator"})
SECRET_KEYS = frozenset(
    {"secret_access_key", "session_token", "service_account_key", "account_key", "sas_key", "client_secret"}
)
_ENDPOINT_KEYS = ("endpoint", "base_url")
_EXPLICIT_CREDENTIALS: dict[str, tuple[frozenset[str], ...]] = {
    "s3": (frozenset({"access_key_id", "secret_access_key"}),),
    "gs": (frozenset({"service_account_key"}),),
    "az": (
        frozenset({"account_name", "account_key"}),
        frozenset({"account_name", "sas_key"}),
        frozenset({"account_name", "client_id", "client_secret", "tenant_id"}),
    ),
}


class StorageConfigError(ValueError):
    """The URL or options can't be used for an organization's bucket (shown to the user as 400)."""

    def __init__(self, message: str, field: str = "url") -> None:
        super().__init__(message)
        self.field = field


@dataclass(frozen=True)
class ByoStorage:
    url: str
    options: dict[str, str]

    @property
    def scheme(self) -> str:
        return urlsplit(self.url).scheme


def validate_byo(url: str, options: Mapping[str, object], settings: Settings) -> ByoStorage:
    """Static checks (no network): scheme, bucket, the option whitelist, explicit credentials in cloud mode."""
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in _CONFIG_KEYS:
        raise StorageConfigError("Use an s3://bucket/prefix, gs://bucket/prefix or az://container/prefix URL.")
    if not parts.netloc or "@" in parts.netloc or parts.query or parts.fragment:
        raise StorageConfigError("The URL names the bucket (and an optional prefix) only; credentials go in options.")
    cloud = settings.deployment_mode == "cloud"
    allowed = _CONFIG_KEYS[parts.scheme] | _CLIENT_KEYS | (frozenset() if cloud else _SELFHOST_ONLY_KEYS)
    converted: dict[str, str] = {}
    for key, value in options.items():
        if key not in allowed:
            raise StorageConfigError(f"Option `{key}` is not supported for {parts.scheme}:// buckets.", field="options")
        if isinstance(value, bool):
            converted[key] = "true" if value else "false"
        elif isinstance(value, (str, int, float)) and str(value).strip():
            converted[key] = str(value).strip()
        elif value not in (None, ""):
            raise StorageConfigError(f"Option `{key}` must be a string, number or boolean.", field="options")
    if cloud and not any(required <= converted.keys() for required in _EXPLICIT_CREDENTIALS[parts.scheme]):
        raise StorageConfigError(
            "Give the bucket's own credentials (an access key, service account key, account key or SAS token).",
            field="options",
        )
    for key in _ENDPOINT_KEYS:
        if key in converted:
            try:
                parse_target(converted[key], allow_private=not cloud)
            except BlockedTargetError as exc:
                raise StorageConfigError(f"`{key}` {exc}.", field="options") from None
    return ByoStorage(url=url.rstrip("/"), options=converted)


async def check_endpoint(byo: ByoStorage, settings: Settings) -> None:
    """Every address the custom endpoint resolves to must be allowed (cloud: public only)."""
    for key in _ENDPOINT_KEYS:
        if key in byo.options:
            target = parse_target(byo.options[key], allow_private=settings.deployment_mode != "cloud")
            try:
                checked_addresses(
                    target.host,
                    await resolve(target.host, target.port),
                    allow_private=settings.deployment_mode != "cloud",
                )
            except BlockedTargetError as exc:
                raise StorageConfigError(f"`{key}`: {exc}.", field="options") from None


def open_byo(byo: ByoStorage) -> BlobStore:
    return ObjectBlobStore(byo.url, byo.options)


def shown_options(options: Mapping[str, str]) -> dict[str, str]:
    """Options as the dashboard may show them: secrets masked."""
    return {key: ("••••" if key in SECRET_KEYS else value) for key, value in sorted(options.items())}


def options_context(config_id: uuid.UUID) -> str:
    return f"storage_configs.options_enc:{config_id}"


def encrypt_options(keyring: Keyring, config_id: uuid.UUID, options: Mapping[str, str]) -> bytes:
    return keyring.encrypt(json.dumps(dict(options), sort_keys=True).encode(), context=options_context(config_id))


def decrypt_options(keyring: Keyring, config: StorageConfig) -> dict[str, str]:
    decoded: dict[str, str] = json.loads(keyring.decrypt(config.options_enc, context=options_context(config.id)))
    return decoded


class StoreResolver:
    """The store each document lives in: the platform's (`blob_store`) or an organization's own bucket."""

    MAX_OPEN = 256

    def __init__(self, platform: BlobStore, keyring: Keyring, settings: Settings) -> None:
        self.platform = platform
        self._keyring = keyring
        self._settings = settings
        self._signer = Signer(settings.secret_key.get_secret_value(), "files-byo")
        self._open: dict[tuple[uuid.UUID, datetime], BlobStore] = {}

    async def get(self, session: AsyncSession, config_id: uuid.UUID | None) -> BlobStore:
        """The store for a configuration id (None: the platform's); `session` is the organization's transaction."""
        if config_id is None:
            return self.platform
        config = await session.get(StorageConfig, config_id)
        if config is None:
            raise StorageUnavailableError("the organization's storage configuration is missing")
        cached = self._open.get((config.id, config.verified_at))
        if cached is not None:
            return cached
        byo = ByoStorage(url=config.url, options=decrypt_options(self._keyring, config))
        try:
            await check_endpoint(byo, self._settings)
        except StorageConfigError as exc:
            raise StorageUnavailableError(str(exc)) from exc
        store = open_byo(byo)
        if len(self._open) >= self.MAX_OPEN:
            self._open.clear()
        self._open[(config.id, config.verified_at)] = store
        return store

    async def for_uploads(self, session: AsyncSession, org_id: uuid.UUID) -> tuple[BlobStore, uuid.UUID | None]:
        """Where a new document of the organization goes, and the configuration to record on it."""
        config_id = (
            await session.execute(select(Organization.storage_config_id).where(Organization.id == org_id))
        ).scalar_one_or_none()
        return await self.get(session, config_id), config_id

    async def signed_url(
        self,
        store: BlobStore,
        config_id: uuid.UUID | None,
        org_id: uuid.UUID,
        key: str,
        *,
        content_type: str,
        disposition: str | None = None,
        ttl_s: int = DEFAULT_SIGNED_URL_TTL_S,
    ) -> str:
        """A short-lived URL a browser can GET: the store's own for the platform store, the app's for a BYO bucket."""
        if config_id is None:
            return await store.signed_get_url(key, ttl_s)
        validate_key(key)
        payload: dict[str, Any] = {"k": key, "c": str(config_id), "o": str(org_id), "t": content_type}
        if disposition:
            payload["d"] = disposition
        token = self._signer.sign(payload, timedelta(seconds=ttl_s))
        return f"{self._settings.public_origin}{BYO_FILES_ROUTE}/{token}"

    def read_token(self, token: str) -> dict[str, Any]:
        """The payload of a `/files/byo/<token>` link; raises BadSignatureError when tampered or expired."""
        return self._signer.unsign(token)


async def stream_first(stream: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Start the stream (so a missing object fails before a response is sent), then yield everything."""
    first = await anext(stream, b"")

    async def rest() -> AsyncIterator[bytes]:
        if first:
            yield first
        async for chunk in stream:
            yield chunk

    return rest()
