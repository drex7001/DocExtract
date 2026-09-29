"""S3-compatible, GCS and Azure backends through obstore (ARCHITECTURE.md §8.2).

`DOCEXTRACT_STORAGE_URL` selects the backend (`s3://bucket/prefix`, `gs://bucket/prefix`,
`az://container/prefix`); `DOCEXTRACT_STORAGE_OPTIONS_JSON` carries obstore configuration
(`endpoint`, `region`, `access_key_id`, `service_account_key`, `account_name`, …) plus HTTP client
options (`allow_http`, `timeout`, …). Ambient platform credentials (IAM roles, workload identity) are
picked up by obstore itself from the standard `AWS_*` / `GOOGLE_*` / `AZURE_*` variables.

Presigned URLs are made with `DOCEXTRACT_STORAGE_PUBLIC_ENDPOINT` when set: the endpoint the API
reaches (e.g. `http://seaweedfs:8333` inside Compose) often differs from the one a browser can
reach (`http://localhost:8333`), and the host is part of the signature (D-014).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import suppress
from datetime import timedelta
from typing import Any, NoReturn
from urllib.parse import urlsplit

import obstore
from obstore.exceptions import BaseError, NotFoundError
from obstore.store import AzureStore, GCSStore, S3Store, from_url

from docextract.storage.base import (
    DEFAULT_SIGNED_URL_TTL_S,
    HEALTHCHECK_PREFIX,
    BlobNotFoundError,
    HashingStream,
    PutResult,
    StorageUnavailableError,
    validate_key,
    validate_prefix,
)

OBJECT_STORE_SCHEMES = frozenset({"s3", "gs", "az"})

# obstore's ClientConfig keys: HTTP client behaviour, shared by every backend.
_CLIENT_OPTION_KEYS = frozenset(
    {
        "allow_http",
        "allow_invalid_certificates",
        "connect_timeout",
        "default_content_type",
        "http1_only",
        "http2_only",
        "pool_idle_timeout",
        "pool_max_idle_per_host",
        "proxy_url",
        "proxy_ca_certificate",
        "proxy_excludes",
        "randomize_addresses",
        "read_timeout",
        "timeout",
        "user_agent",
    }
)
# The config key that overrides where requests (and so presigned URLs) go, per scheme.
_ENDPOINT_KEY = {"s3": "endpoint", "gs": "base_url", "az": "endpoint"}
# obstore raises the builtin FileNotFoundError for missing objects (its NotFoundError in some paths).
_NOT_FOUND = (NotFoundError, FileNotFoundError)
# Anything else from obstore or the network means the backend is unavailable.
_FAILURES = (BaseError, OSError)
_DELETE_BATCH = 1000
_READ_CHUNK = 256 * 1024


def split_options(options: Mapping[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """Split `STORAGE_OPTIONS_JSON` into (store config, HTTP client options)."""
    config = {key: value for key, value in options.items() if key not in _CLIENT_OPTION_KEYS}
    client = {key: value for key, value in options.items() if key in _CLIENT_OPTION_KEYS}
    return config, client


def endpoint_option(scheme: str, options: Mapping[str, str]) -> str | None:
    return options.get(_ENDPOINT_KEY.get(scheme, "endpoint"))


def _unavailable(action: str, location: str, exc: Exception) -> NoReturn:
    raise StorageUnavailableError(f"cannot {action} {location}: {exc}") from exc


class ObjectBlobStore:
    def __init__(self, url: str, options: Mapping[str, str], *, public_endpoint: str | None = None) -> None:
        scheme = urlsplit(url).scheme
        if scheme not in OBJECT_STORE_SCHEMES:
            raise ValueError(f"unsupported object store scheme {scheme!r}")
        self.url = url.rstrip("/")
        self.scheme = scheme
        config, client = split_options(options)
        self._store: S3Store | GCSStore | AzureStore = self._open(url, config, client)
        if public_endpoint:
            self._signing_store = self._open(url, {**config, _ENDPOINT_KEY[scheme]: public_endpoint}, client)
        else:
            self._signing_store = self._store

    @staticmethod
    def _open(url: str, config: dict[str, str], client: dict[str, str]) -> S3Store | GCSStore | AzureStore:
        store: Any = from_url(url, config=config, client_options=client)  # type: ignore[call-overload]
        assert isinstance(store, (S3Store, GCSStore, AzureStore))
        return store

    @property
    def description(self) -> str:
        return self.url  # credentials live in the options, never in the URL

    async def put_stream(
        self, key: str, stream: AsyncIterator[bytes], content_type: str, *, content_disposition: str | None = None
    ) -> PutResult:
        validate_key(key)
        hashing = HashingStream(stream)
        attributes: dict[str, str] = {"Content-Type": content_type}
        if content_disposition:
            attributes["Content-Disposition"] = content_disposition
        try:
            # An exception raised by the stream propagates unchanged and obstore aborts the upload.
            await obstore.put_async(self._store, key, hashing, attributes=attributes)
        except _FAILURES as exc:
            _unavailable("write to", self.url, exc)
        return PutResult(key=key, size=hashing.size, sha256=hashing.hexdigest)

    async def get_stream(self, key: str) -> AsyncIterator[bytes]:
        validate_key(key)
        try:
            result = await obstore.get_async(self._store, key)
            async for chunk in result.stream(min_chunk_size=_READ_CHUNK):
                yield bytes(chunk)
        except _NOT_FOUND:
            raise BlobNotFoundError(key) from None
        except _FAILURES as exc:
            _unavailable("read from", self.url, exc)

    async def get_bytes(self, key: str) -> bytes:
        return b"".join([chunk async for chunk in self.get_stream(key)])

    async def delete_prefix(self, prefix: str) -> int:
        validate_prefix(prefix)
        try:
            paths = [meta["path"] async for batch in obstore.list(self._store, prefix=prefix) for meta in batch]
            for start in range(0, len(paths), _DELETE_BATCH):
                await obstore.delete_async(self._store, paths[start : start + _DELETE_BATCH])
        except _FAILURES as exc:
            _unavailable("delete under", self.url, exc)
        return len(paths)

    async def list_folders(self, prefix: str = "") -> list[str]:
        if prefix:
            validate_prefix(prefix)
        try:
            listing = await obstore.list_with_delimiter_async(self._store, prefix=prefix or None)
        except _FAILURES as exc:
            _unavailable("list", self.url, exc)
        folders = (str(common).rstrip("/") + "/" for common in listing["common_prefixes"])
        return sorted(folder for folder in folders if not folder.startswith("."))

    async def signed_get_url(self, key: str, ttl_s: int = DEFAULT_SIGNED_URL_TTL_S) -> str:
        validate_key(key)
        try:
            return await obstore.sign_async(self._signing_store, "GET", key, timedelta(seconds=ttl_s))
        except _FAILURES as exc:
            _unavailable("presign a URL for", self.url, exc)

    async def ping(self) -> None:
        """Cheap reachability + credentials check (one HEAD of a key that normally doesn't exist)."""
        try:
            await obstore.head_async(self._store, f"{HEALTHCHECK_PREFIX}ping")
        except _NOT_FOUND:
            return
        except _FAILURES as exc:
            _unavailable("reach", self.url, exc)

    async def healthcheck(self) -> None:
        key = f"{HEALTHCHECK_PREFIX}{uuid.uuid4().hex}"
        payload = uuid.uuid4().bytes

        async def one_chunk() -> AsyncIterator[bytes]:
            yield payload

        try:
            await self.put_stream(key, one_chunk(), "application/octet-stream")
            try:
                if await self.get_bytes(key) != payload:
                    raise StorageUnavailableError("probe object read back with different content")
            except BlobNotFoundError as exc:
                raise StorageUnavailableError("probe object vanished after writing") from exc
        except BaseException:
            with suppress(*_FAILURES):  # best effort; the original failure is what matters
                await obstore.delete_async(self._store, key)
            raise
        try:  # deleting is part of the probe: retention purges need it
            await obstore.delete_async(self._store, key)
        except _FAILURES as exc:
            _unavailable("delete the probe object in", self.url, exc)
