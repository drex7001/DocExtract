"""`file://` backend: a directory on local disk (single-node self-host, the Compose default).

Writes go to a temporary file in the target directory, are fsynced, then atomically renamed, so a
crashed or rejected upload never leaves a partial object. Object attributes (content type,
disposition) live in a sidecar `<name>.dxmeta.json`. Signed URLs point at the API's own
`/files/<token>` route; the token is an HMAC-signed `{key, exp}` (ARCHITECTURE.md §8.2).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from typing import IO

from docextract.security.tokens import Signer
from docextract.storage.base import (
    DEFAULT_SIGNED_URL_TTL_S,
    HEALTHCHECK_PREFIX,
    BlobNotFoundError,
    HashingStream,
    InvalidKeyError,
    ObjectAttributes,
    PutResult,
    StorageUnavailableError,
    validate_key,
    validate_prefix,
)

META_SUFFIX = ".dxmeta.json"
FILES_ROUTE = "/files"
_WRITE_BUFFER = 1024 * 1024
_READ_CHUNK = 256 * 1024


def _write_all(handle: IO[bytes], data: bytes) -> None:
    handle.write(data)


def _sync_and_close(handle: IO[bytes]) -> None:
    handle.flush()
    os.fsync(handle.fileno())
    handle.close()


def _write_file_atomically(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with temporary.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _count_and_remove(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    count = sum(
        1
        for path in directory.rglob("*")
        if path.is_file() and not path.name.endswith(META_SUFFIX) and not path.name.endswith(".tmp")
    )
    shutil.rmtree(directory)
    return count


class LocalBlobStore:
    def __init__(self, root: Path, *, signer: Signer, public_origin: str) -> None:
        self.root = root
        self._signer = signer
        self._public_origin = public_origin.rstrip("/")

    @property
    def description(self) -> str:
        return f"file://{self.root}"

    def path_for(self, key: str) -> Path:
        validate_key(key)
        if key.endswith(META_SUFFIX):
            raise InvalidKeyError(f"invalid object key {key!r}")
        path = self.root / key
        # validate_key already rules out `..` and absolute paths; this guards symlinks under root.
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise InvalidKeyError(f"invalid object key {key!r}")
        return path

    async def put_stream(
        self, key: str, stream: AsyncIterator[bytes], content_type: str, *, content_disposition: str | None = None
    ) -> PutResult:
        path = self.path_for(key)
        hashing = HashingStream(stream)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
            handle = await asyncio.to_thread(temporary.open, "wb")
        except OSError as exc:
            raise StorageUnavailableError(f"cannot write to {self.root}: {exc}") from exc
        try:
            buffer = bytearray()
            async for chunk in hashing:  # errors raised by the stream itself propagate unchanged
                buffer += chunk
                if len(buffer) >= _WRITE_BUFFER:
                    await self._io(_write_all, handle, bytes(buffer))
                    buffer.clear()
            if buffer:
                await self._io(_write_all, handle, bytes(buffer))
            await self._io(_sync_and_close, handle)
            meta = json.dumps({"content_type": content_type, "content_disposition": content_disposition}).encode()
            await self._io(_write_file_atomically, path.with_name(path.name + META_SUFFIX), meta)
            await self._io(os.replace, temporary, path)
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
        return PutResult(key=key, size=hashing.size, sha256=hashing.hexdigest)

    async def _io(self, function: Callable[..., object], *args: object) -> None:
        try:
            await asyncio.to_thread(function, *args)
        except OSError as exc:
            raise StorageUnavailableError(f"cannot write to {self.root}: {exc}") from exc

    async def get_stream(self, key: str) -> AsyncIterator[bytes]:
        path = self.path_for(key)
        try:
            handle = await asyncio.to_thread(path.open, "rb")
        except FileNotFoundError:
            raise BlobNotFoundError(key) from None
        except OSError as exc:
            raise StorageUnavailableError(f"cannot read from {self.root}: {exc}") from exc
        try:
            while chunk := await asyncio.to_thread(handle.read, _READ_CHUNK):
                yield chunk
        finally:
            handle.close()

    async def get_bytes(self, key: str) -> bytes:
        return b"".join([chunk async for chunk in self.get_stream(key)])

    async def delete_prefix(self, prefix: str) -> int:
        validate_prefix(prefix)
        try:
            return await asyncio.to_thread(_count_and_remove, self.root / prefix.rstrip("/"))
        except OSError as exc:
            raise StorageUnavailableError(f"cannot delete under {self.root}: {exc}") from exc

    async def list_folders(self, prefix: str = "") -> list[str]:
        if prefix:
            validate_prefix(prefix)

        def scan() -> list[str]:
            directory = self.root / prefix.rstrip("/") if prefix else self.root
            if not directory.is_dir():
                return []
            with os.scandir(directory) as entries:
                return sorted(
                    f"{prefix}{entry.name}/"
                    for entry in entries
                    if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".")
                )

        try:
            return await asyncio.to_thread(scan)
        except OSError as exc:
            raise StorageUnavailableError(f"cannot list {self.root}: {exc}") from exc

    async def signed_get_url(self, key: str, ttl_s: int = DEFAULT_SIGNED_URL_TTL_S) -> str:
        validate_key(key)
        token = self._signer.sign({"k": key}, timedelta(seconds=ttl_s))
        return f"{self._public_origin}{FILES_ROUTE}/{token}"

    def key_from_token(self, token: str) -> str:
        """The key a `/files/<token>` URL grants; raises BadSignatureError if tampered or expired."""
        key = self._signer.unsign(token).get("k")
        if not isinstance(key, str):
            raise InvalidKeyError("token carries no key")
        return validate_key(key)

    async def attributes(self, key: str) -> ObjectAttributes:
        path = self.path_for(key)
        try:
            raw = await asyncio.to_thread(path.with_name(path.name + META_SUFFIX).read_bytes)
            meta = json.loads(raw)
        except (OSError, ValueError):
            return ObjectAttributes()  # safe default: opaque bytes, downloaded as an attachment
        return ObjectAttributes(
            content_type=str(meta.get("content_type") or "application/octet-stream"),
            content_disposition=meta.get("content_disposition"),
        )

    async def ping(self) -> None:
        def check() -> None:
            try:
                self.root.mkdir(parents=True, exist_ok=True)  # a fresh volume is ready, not broken
            except OSError as exc:
                raise StorageUnavailableError(f"cannot create {self.root}: {exc}") from exc
            if not os.access(self.root, os.W_OK):
                raise StorageUnavailableError(f"{self.root} is not writable")

        await asyncio.to_thread(check)

    async def healthcheck(self) -> None:
        key = f"{HEALTHCHECK_PREFIX}{uuid.uuid4().hex}"
        payload = uuid.uuid4().bytes

        async def one_chunk() -> AsyncIterator[bytes]:
            yield payload

        try:
            await self.put_stream(key, one_chunk(), "application/octet-stream")
            if await self.get_bytes(key) != payload:
                raise StorageUnavailableError("probe object read back with different content")
        except BlobNotFoundError as exc:
            raise StorageUnavailableError("probe object vanished after writing") from exc
        finally:
            await asyncio.to_thread(self._remove_probe, key)

    def _remove_probe(self, key: str) -> None:
        path = self.root / key
        with suppress(OSError):  # best effort; a failed probe already raised its own error
            path.unlink(missing_ok=True)
            path.with_name(path.name + META_SUFFIX).unlink(missing_ok=True)
