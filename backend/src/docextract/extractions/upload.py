"""`POST /v1/extractions`: streaming upload (ARCHITECTURE.md §9, §17, Appendix A.2; D-014, D-016, D-020).

The multipart body streams through the parser straight into `BlobStore.put_stream` — never held in
memory — while the first KB is sniffed for the real file type, the bytes are hashed (SHA-256) and
counted against the 20 MB limit. A PDF is also spooled to a temporary file so PDFium can count its
pages (10 at most). Then, in one transaction: template resolution, the test-key cap or credit
reservation, the extraction row, the idempotency key and the `process_extraction` job.

The object key is fixed before the upload starts (`org_<id>/ext_<id>/original.<ext>`); if anything
fails after bytes were written, the whole prefix is deleted again (D-020).

Idempotency (per org, 24 h): a known key with the same file hash replays the original 202 response,
a different file is 409 `idempotency_conflict`. A replayed upload's file is hashed but not stored.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
import unicodedata
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Literal

from fastapi import Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from docextract import clock, jsonutil
from docextract.auth.api_keys import ApiKeyContext
from docextract.billing.credits import Credits, InsufficientCreditsError
from docextract.billing.entitlements import Entitlements, entitlements, job_priority
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.errors import APIError
from docextract.extractions import service
from docextract.extractions.multipart import (
    BodyTooLargeError,
    MultipartError,
    MultipartReader,
    Part,
    PartTooLargeError,
    parse_boundary,
)
from docextract.extractions.sniff import SNIFF_BYTES, FileKind, sniff
from docextract.ids import encode_public_id, uuid7
from docextract.logs import get_logger
from docextract.pdf import probe_pdf
from docextract.queue.jobqueue import JobQueue
from docextract.responses import DecimalJSONResponse
from docextract.storage.base import BlobStore, StorageUnavailableError
from docextract.storage.byo import StoreResolver
from docextract.storage.keys import extraction_prefix, original_key
from docextract.templates.service import (
    AUTO,
    ResolvedTemplate,
    builtin_default_key,
    default_template_key,
    resolve_template,
)
from docextract.webhooks import ssrf
from docextract.webhooks.service import has_default_endpoint

log = get_logger("docextract.upload")

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_PAGES = 10
MAX_METADATA_BYTES = 4096
MAX_BODY_BYTES = MAX_FILE_BYTES + 1024 * 1024  # file + form fields + multipart framing
FIELD_LIMITS = {"template": 128, "template_version": 32, "metadata": MAX_METADATA_BYTES, "webhook_url": 2048}
EXPECTED_FIELDS = "file, template, template_version, metadata, webhook_url"

_TEMPLATE = re.compile(r"^(auto|[a-z][a-z0-9_]{0,63})$")
_VERSION = re.compile(r"^[1-9][0-9]{0,8}$")
_IDEMPOTENCY_KEY = re.compile(r"^[\x21-\x7e]{1,255}$")
_SPOOL_FLUSH = 1024 * 1024


class FileTooLargeError(Exception):
    pass


def _invalid(message: str, **extra: Any) -> APIError:
    return APIError(400, "invalid_request", message, **extra)


def _too_large() -> APIError:
    return APIError(413, "file_too_large", "File exceeds 20 MB.", max_bytes=MAX_FILE_BYTES)


def sanitize_file_name(raw: str | None) -> str | None:
    """Keep a display name only: no path, no control characters, at most 255 characters."""
    if not raw:
        return None
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(char for char in name if unicodedata.category(char)[0] != "C")
    name = " ".join(name.split())[:255]
    return name or None


# ---- form fields -----------------------------------------------------------------------------------


@dataclass
class UploadForm:
    template: str | None = None
    template_version: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    webhook_url: str | None = None
    allow_private_webhooks: bool = False  # DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS (D-031)


def _text(name: str, raw: bytes) -> str:
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise _invalid(f"`{name}` must be UTF-8 text.") from None


def parse_field(form: UploadForm, name: str, raw: bytes) -> None:
    if name == "template":
        value = _text(name, raw)
        if not _TEMPLATE.match(value):
            raise _invalid("`template` must be a template key (e.g. `invoice`) or `auto`.")
        form.template = value
    elif name == "template_version":
        value = _text(name, raw)
        if not _VERSION.match(value):
            raise _invalid("`template_version` must be a positive integer.")
        form.template_version = int(value)
    elif name == "metadata":
        try:
            metadata = jsonutil.loads(raw)
        except ValueError:
            raise APIError(400, "invalid_metadata", "`metadata` must be a JSON object.") from None
        if not isinstance(metadata, dict):
            raise APIError(400, "invalid_metadata", "`metadata` must be a JSON object.")
        form.metadata = metadata
    elif name == "webhook_url":
        value = _text(name, raw)
        try:  # syntax and literal addresses now; the host's addresses are checked on every send (ssrf.py)
            ssrf.parse_target(value, allow_private=form.allow_private_webhooks)
        except ssrf.BlockedTargetError as exc:
            raise APIError(400, "invalid_webhook_url", f"`webhook_url` {exc}.") from None
        form.webhook_url = value


def _field_too_large(exc: PartTooLargeError) -> APIError:
    if exc.name == "metadata":
        return APIError(400, "invalid_metadata", "`metadata` exceeds 4 KB.")
    if exc.name == "webhook_url":
        return APIError(400, "invalid_webhook_url", "`webhook_url` is too long.")
    return _invalid(f"`{exc.name}` is too long.")


# ---- the file part ---------------------------------------------------------------------------------


@dataclass
class ReceivedFile:
    kind: FileKind
    size: int
    sha256: str
    file_name: str | None
    key: str | None  # None when the bytes were only hashed (idempotent replay)
    page_count: int | None
    pdf_problem: str | None = None


class _Intake:
    """Yields the file's chunks once, hashing, counting against the limit and (for PDFs) spooling."""

    def __init__(self, head: list[bytes], rest: AsyncIterator[bytes], spool: IO[bytes] | None) -> None:
        self._head = head
        self._rest = rest
        self._spool = spool
        self._pending = bytearray()
        self._sha256 = hashlib.sha256()
        self.size = 0

    @property
    def sha256(self) -> str:
        return self._sha256.hexdigest()

    async def _accept(self, chunk: bytes) -> bytes:
        self.size += len(chunk)
        if self.size > MAX_FILE_BYTES:
            raise FileTooLargeError
        self._sha256.update(chunk)
        if self._spool is not None:
            self._pending += chunk
            if len(self._pending) >= _SPOOL_FLUSH:
                await self.flush()
        return chunk

    async def flush(self) -> None:
        if self._spool is not None and self._pending:
            await asyncio.to_thread(self._spool.write, bytes(self._pending))
            self._pending.clear()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._head:
            yield await self._accept(chunk)
        async for chunk in self._rest:
            yield await self._accept(chunk)
        await self.flush()


async def receive_file(
    part: Part, *, store: BlobStore, key_for: Callable[[FileKind], str], store_bytes: bool
) -> ReceivedFile:
    chunks = part.stream()
    head: list[bytes] = []
    size = 0
    while size < SNIFF_BYTES:
        chunk = await anext(chunks, None)
        if chunk is None:
            break
        head.append(chunk)
        size += len(chunk)
    kind = sniff(b"".join(head))
    if kind is None:
        raise APIError(
            415,
            "unsupported_file_type",
            "Unsupported file type. Upload a PDF, JPEG, PNG, WEBP or HEIC file.",
        )

    spool_path: Path | None = None
    spool: IO[bytes] | None = None
    if kind.is_pdf and store_bytes:
        handle, name = await asyncio.to_thread(tempfile.mkstemp, prefix="dx-upload-", suffix=".pdf")
        spool_path = Path(name)
        spool = os.fdopen(handle, "wb")
    try:
        intake = _Intake(head, chunks, spool)
        key = key_for(kind) if store_bytes else None
        if key is not None:
            await store.put_stream(key, aiter(intake), kind.mime, content_disposition="attachment")
        else:
            async for _ in intake:
                pass
        page_count: int | None = 1
        problem: str | None = None
        if spool is not None and spool_path is not None:
            await asyncio.to_thread(spool.close)
            probe = await probe_pdf(spool_path)
            page_count, problem = probe.page_count, probe.problem
        elif kind.is_pdf:
            page_count = None  # a replayed upload is only hashed
        return ReceivedFile(
            kind=kind,
            size=intake.size,
            sha256=intake.sha256,
            file_name=sanitize_file_name(part.filename),
            key=key,
            page_count=page_count,
            pdf_problem=problem,
        )
    finally:
        if spool is not None:
            with suppress(OSError):
                spool.close()
        if spool_path is not None:
            with suppress(OSError):
                await asyncio.to_thread(spool_path.unlink)


# ---- the request -----------------------------------------------------------------------------------


def _idempotency_key(raw: str | None) -> str | None:
    if raw is None:
        return None
    if not _IDEMPOTENCY_KEY.match(raw):
        raise _invalid("`Idempotency-Key` must be 1-255 printable ASCII characters without spaces.")
    return raw


def _created(extraction_id: uuid.UUID, *, replayed: bool = False) -> Response:
    ext_id = encode_public_id("ext", extraction_id)
    headers = {"Location": f"/v1/extractions/{ext_id}"}
    if replayed:
        headers["Idempotent-Replayed"] = "true"
    return DecimalJSONResponse({"id": ext_id, "status": "queued"}, status_code=202, headers=headers)


def _replay_or_conflict(extraction_id: uuid.UUID, recorded_sha256: str, sha256: str) -> Response:
    if recorded_sha256 != sha256:
        raise APIError(409, "idempotency_conflict", "This Idempotency-Key was already used with a different file.")
    return _created(extraction_id, replayed=True)


async def _read_form(
    reader: MultipartReader,
    *,
    store: BlobStore,
    key_for: Callable[[FileKind], str],
    store_bytes: bool,
    allow_private_webhooks: bool = False,
) -> tuple[UploadForm, ReceivedFile]:
    form = UploadForm(allow_private_webhooks=allow_private_webhooks)
    received: ReceivedFile | None = None
    seen: set[str] = set()
    while (part := await reader.next_part()) is not None:
        if part.name in seen:
            raise _invalid(f"The form field `{part.name}` was sent more than once.")
        seen.add(part.name)
        if part.name == "file":
            if part.filename is None:
                raise _invalid("`file` must be a file part (Content-Disposition with a filename).")
            received = await receive_file(part, store=store, key_for=key_for, store_bytes=store_bytes)
        elif part.name in FIELD_LIMITS:
            parse_field(form, part.name, await part.read(FIELD_LIMITS[part.name]))
        else:
            raise _invalid(f"Unknown form field `{part.name}`. Expected: {EXPECTED_FIELDS}.")
    if received is None:
        raise _invalid("The `file` field is required.")
    return form, received


async def _resolve(
    session: AsyncSession, org_id: uuid.UUID, form: UploadForm, ent: Entitlements
) -> tuple[str, ResolvedTemplate | None]:
    if form.template_version is not None and form.template in (None, AUTO):
        raise _invalid("`template_version` needs an explicit `template` key.")
    if form.template == AUTO:
        ent.require("auto_classify")
    key = form.template or await default_template_key(session, org_id)
    if key == AUTO and not ent.has("auto_classify"):
        # An `auto` default kept from a plan that had automatic classification: the built-in default instead.
        key = await builtin_default_key(session) or AUTO
    if key == AUTO:
        return AUTO, None
    template = await resolve_template(session, key, form.template_version)
    if template is None:
        detail = f"version {form.template_version} of " if form.template_version else ""
        raise APIError(404, "template_not_found", f"No published {detail}template `{key}`.", template=key)
    return key, template


@dataclass(frozen=True)
class Uploader:
    """Who uploads: an API key (`/v1`, source `api`) or a signed-in member (dashboard, always live)."""

    org_id: uuid.UUID
    source: Literal["api", "dashboard"]
    mode: str
    api_key_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None

    @classmethod
    def api(cls, api_key: ApiKeyContext) -> Uploader:
        return cls(org_id=api_key.org_id, source="api", mode=api_key.mode, api_key_id=api_key.key_id)


async def create_from_upload(request: Request, uploader: Uploader) -> Response:
    app = request.app
    db: Database = app.state.db
    stores: StoreResolver = app.state.stores
    credits: Credits = app.state.credits
    job_queue: JobQueue = app.state.job_queue
    org_id = uploader.org_id

    try:
        boundary = parse_boundary(request.headers.get("content-type"))
    except MultipartError as exc:
        raise _invalid(str(exc)) from None
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise _too_large()
    idempotency_key = _idempotency_key(request.headers.get("idempotency-key"))

    now = clock.utcnow()
    extraction_id = uuid7()
    earlier = None
    try:
        async with tenant_session(db, org_id) as session:
            if idempotency_key is not None:
                earlier = await service.find_idempotent(session, idempotency_key, now)
            # The organization's own bucket when it has one (§8.3); the document remembers which.
            store, storage_config_id = await stores.for_uploads(session, org_id)
    except StorageUnavailableError as exc:
        log.error("upload_storage_unavailable", error=str(exc))
        raise APIError(503, "storage_unavailable", "Storage is temporarily unavailable. Retry later.") from None

    reader = MultipartReader(request.stream(), boundary, max_body_bytes=MAX_BODY_BYTES)
    prefix = extraction_prefix(org_id, extraction_id)
    committed = False
    try:
        try:
            form, received = await _read_form(
                reader,
                store=store,
                key_for=lambda kind: original_key(org_id, extraction_id, kind.extension),
                store_bytes=earlier is None,
                allow_private_webhooks=app.state.settings.webhook_allow_private_networks,
            )
        except MultipartError as exc:
            raise _invalid(str(exc)) from None
        except (BodyTooLargeError, FileTooLargeError):
            raise _too_large() from None
        except PartTooLargeError as exc:
            raise _field_too_large(exc) from None
        except StorageUnavailableError as exc:
            log.error("upload_storage_unavailable", error=str(exc))
            raise APIError(503, "storage_unavailable", "Storage is temporarily unavailable. Retry later.") from None

        if earlier is not None:
            return _replay_or_conflict(earlier.extraction_id, earlier.file_sha256, received.sha256)
        if received.page_count is not None and received.page_count > MAX_PAGES:
            raise APIError(
                422,
                "too_many_pages",
                f"The document has {received.page_count} pages; the limit is {MAX_PAGES}.",
                pages=received.page_count,
                max_pages=MAX_PAGES,
            )
        assert received.key is not None

        try:
            async with tenant_session(db, org_id) as session:
                ent = await entitlements(session, app.state.settings, org_id)
                template_key, template = await _resolve(session, org_id, form, ent)
                if form.webhook_url is not None:
                    ent.require("webhooks")
                if form.webhook_url is not None and not await has_default_endpoint(session):
                    raise APIError(
                        400,
                        "invalid_webhook_url",
                        "`webhook_url` is signed with the organization's default webhook endpoint secret; "
                        "configure a default webhook endpoint first.",
                    )
                await service.insert_extraction(
                    session,
                    new=service.NewExtraction(
                        id=extraction_id,
                        org_id=org_id,
                        api_key_id=uploader.api_key_id,
                        user_id=uploader.user_id,
                        source=uploader.source,
                        mode=uploader.mode,
                        template_key=template_key,
                        template=template,
                        file_name=received.file_name,
                        file_mime=received.kind.mime,
                        file_size=received.size,
                        file_sha256=received.sha256,
                        storage_key=received.key,
                        storage_config_id=storage_config_id,
                        page_count=received.page_count,
                        idempotency_key=idempotency_key,
                        webhook_url=form.webhook_url,
                        metadata=form.metadata,
                    ),
                    credits=credits,
                    job_queue=job_queue,
                    now=now,
                    priority=job_priority(ent),
                )
        except InsufficientCreditsError as exc:
            raise APIError(
                402,
                "insufficient_credits",
                "Not enough page credits for this document.",
                pages_required=exc.pages_required,
                pages_remaining=exc.pages_remaining,
            ) from None
        except IntegrityError:
            if idempotency_key is None:
                raise
            # A concurrent request with the same Idempotency-Key committed first: answer like a retry.
            async with tenant_session(db, org_id) as session:
                winner = await service.find_idempotent(session, idempotency_key, now)
            if winner is None:
                raise
            return _replay_or_conflict(winner.extraction_id, winner.file_sha256, received.sha256)
        committed = True
        log.info(
            "extraction_created",
            extraction_id=encode_public_id("ext", extraction_id),
            pages=received.page_count,
            mime=received.kind.mime,
            pdf_problem=received.pdf_problem,
        )
        return _created(extraction_id)
    finally:
        if not committed:
            with suppress(Exception):  # best effort (D-020); the upload's own error is what matters
                await store.delete_prefix(prefix)
