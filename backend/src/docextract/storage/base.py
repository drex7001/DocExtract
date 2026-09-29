"""The `BlobStore` interface (ARCHITECTURE.md §8.1) and what every backend shares.

Keys are relative, `/`-separated paths (`org_<id>/ext_<id>/original.pdf`, see `keys.py`); a backend
may prepend its own configured prefix. Objects carry a content type and, for originals, a
`Content-Disposition: attachment` attribute so a signed URL never renders them inline (§17).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

# Signed GET URLs live this long unless the caller asks otherwise (§8.1 default).
DEFAULT_SIGNED_URL_TTL_S = 300
HEALTHCHECK_PREFIX = ".docextract-healthcheck/"

_KEY_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MAX_KEY_LEN = 512


class StorageError(Exception):
    """Base class for storage failures."""


class StorageUnavailableError(StorageError):
    """The backend could not be reached or refused the operation (network, credentials, bucket).
    Request handlers turn it into 503 `storage_unavailable` (ARCHITECTURE.md §18)."""


class BlobNotFoundError(StorageError, KeyError):
    """No object at the requested key."""


class InvalidKeyError(StorageError, ValueError):
    """The key is not a safe relative object path."""


@dataclass(frozen=True)
class PutResult:
    key: str
    size: int
    sha256: str  # hex digest of the bytes written


@dataclass(frozen=True)
class ObjectAttributes:
    content_type: str = "application/octet-stream"
    # `attachment` for originals; page images are served inline to the review UI.
    content_disposition: str | None = None


class BlobStore(Protocol):
    """Object storage used for originals, rendered pages and page text."""

    @property
    def description(self) -> str:
        """Human-readable location without credentials (doctor, logs)."""
        ...

    async def put_stream(
        self, key: str, stream: AsyncIterator[bytes], content_type: str, *, content_disposition: str | None = None
    ) -> PutResult:
        """Write the stream to `key` (replacing any object there). Partial writes never become
        visible: on error nothing is left at `key`. Errors raised by the stream propagate."""
        ...

    def get_stream(self, key: str) -> AsyncIterator[bytes]:
        """Stream the object's bytes; raises BlobNotFoundError when it does not exist."""
        ...

    async def get_bytes(self, key: str) -> bytes: ...

    async def delete_prefix(self, prefix: str) -> int:
        """Delete every object under `prefix` (which must end with `/`); returns how many."""
        ...

    async def list_folders(self, prefix: str = "") -> list[str]:
        """The immediate "sub-folders" under `prefix` ("" = the root), each ending with `/`; used by
        the orphan sweep to walk `org_*/ext_*/` without listing every object."""
        ...

    async def signed_get_url(self, key: str, ttl_s: int = DEFAULT_SIGNED_URL_TTL_S) -> str:
        """A time-limited URL a browser or client can GET without other credentials."""
        ...

    async def ping(self) -> None:
        """Cheap reachability check for `/readyz` (no writes); raises StorageUnavailableError."""
        ...

    async def healthcheck(self) -> None:
        """Write, read back and delete a probe object; raises StorageUnavailableError on failure."""
        ...


def validate_key(key: str) -> str:
    """Accept only relative paths made of safe segments: no `..`, no absolute paths, no empty or
    hidden segments except the reserved healthcheck prefix. Returns the key unchanged."""
    body = key.removeprefix(HEALTHCHECK_PREFIX)
    if not key or len(key) > _MAX_KEY_LEN or not body or not all(_KEY_SEGMENT.match(s) for s in body.split("/")):
        raise InvalidKeyError(f"invalid object key {key!r}")
    return key


def validate_prefix(prefix: str) -> str:
    if not prefix.endswith("/"):
        raise InvalidKeyError(f"prefix must end with '/': {prefix!r}")
    validate_key(prefix.rstrip("/"))
    return prefix


class HashingStream:
    """Wraps a byte stream, counting and hashing what passes through (for `PutResult`)."""

    def __init__(self, stream: AsyncIterator[bytes]) -> None:
        self._stream = stream
        self._sha256 = hashlib.sha256()
        self.size = 0

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[bytes]:
        async for chunk in self._stream:
            if chunk:
                self._sha256.update(chunk)
                self.size += len(chunk)
                yield chunk

    @property
    def hexdigest(self) -> str:
        return self._sha256.hexdigest()
