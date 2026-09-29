"""Units behind the upload: magic-byte sniffing, the streaming multipart reader, PDF probing, file-name
sanitizing, the idempotency purge, and the `process_extraction` job reaching a real worker."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, text

from docextract import clock
from docextract.db.engine import Database
from docextract.extractions.models import IdempotencyKey
from docextract.extractions.multipart import (
    BodyTooLargeError,
    MultipartError,
    MultipartReader,
    PartTooLargeError,
    parse_boundary,
)
from docextract.extractions.sniff import HEIC, JPEG, PDF, PNG, WEBP, sniff
from docextract.extractions.upload import sanitize_file_name
from docextract.pdf import probe_pdf
from docextract.queue.runner import run_worker

from . import apiutil
from .conftest import make_settings

ClientFactory = Callable[..., Awaitable[httpx.AsyncClient]]


@pytest.mark.parametrize(
    ("head", "kind"),
    [
        (b"%PDF-1.7\n", PDF),
        (b"\xef\xbb\xbf  junk before the header %PDF-1.4\n", PDF),
        (apiutil.png_bytes(), PNG),
        (apiutil.JPEG, JPEG),
        (apiutil.WEBP, WEBP),
        (apiutil.HEIC, HEIC),
        (b"\x00\x00\x00\x18ftypmif1\x00\x00\x00\x00mif1heic", HEIC),
        (apiutil.AVIF, None),
        (b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isomiso2", None),  # MP4
        (b"GIF89a", None),
        (b"%!PS-Adobe-3.0", None),
        (b"x" * 1024 + b"%PDF-1.7", None),  # header beyond the first KB
        (b"", None),
    ],
)
def test_sniff(head: bytes, kind: object) -> None:
    assert sniff(head) == kind


async def _chunks(data: bytes, size: int) -> AsyncIterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


@pytest.mark.parametrize("chunk_size", [1, 7, 64, 1 << 20])
async def test_multipart_reader_keeps_each_parts_headers(chunk_size: int) -> None:
    # Regression: with several parts in one chunk the parser runs ahead; headers must not bleed over.
    body, content_type = apiutil.multipart(
        [
            ("metadata", None, None, b'{"a": 1}'),
            ("file", 'we"ird.pdf', "application/pdf", b"%PDF-1.7 body"),
            ("template", None, None, b"invoice"),
        ]
    )
    reader = MultipartReader(_chunks(body, chunk_size), parse_boundary(content_type), max_body_bytes=1 << 20)
    parts = []
    while (part := await reader.next_part()) is not None:
        parts.append((part.name, part.filename, part.content_type, await part.read(1024)))
    assert parts == [
        ("metadata", None, None, b'{"a": 1}'),
        ("file", 'we"ird.pdf', "application/pdf", b"%PDF-1.7 body"),
        ("template", None, None, b"invoice"),
    ]


async def test_multipart_reader_limits_and_errors() -> None:
    body, content_type = apiutil.multipart([("file", "a.pdf", None, b"x" * 5000)])
    boundary = parse_boundary(content_type)

    reader = MultipartReader(_chunks(body, 512), boundary, max_body_bytes=1000)
    part = await reader.next_part()
    assert part is not None
    with pytest.raises(BodyTooLargeError):
        await part.drain()

    reader = MultipartReader(_chunks(body, 512), boundary, max_body_bytes=1 << 20)
    part = await reader.next_part()
    assert part is not None
    with pytest.raises(PartTooLargeError):
        await part.read(100)

    reader = MultipartReader(_chunks(body[:-50], 512), boundary, max_body_bytes=1 << 20)
    part = await reader.next_part()
    assert part is not None
    with pytest.raises(MultipartError, match="ended unexpectedly"):
        await part.drain()

    reader = MultipartReader(_chunks(b"this is not multipart at all", 8), boundary, max_body_bytes=1 << 20)
    with pytest.raises(MultipartError):
        await reader.next_part()

    no_name, no_name_type = apiutil.multipart([("", None, None, b"x")])
    reader = MultipartReader(_chunks(no_name, 64), parse_boundary(no_name_type), max_body_bytes=1 << 20)
    with pytest.raises(MultipartError, match="with a name"):
        await reader.next_part()

    for bad in (None, "application/json", "multipart/form-data", "multipart/mixed; boundary=x"):
        with pytest.raises(MultipartError):
            parse_boundary(bad)


async def test_pdf_probe(tmp_path: Path) -> None:
    cases = {
        "three.pdf": (apiutil.pdf_with_pages(3), 3, None),
        "encrypted.pdf": (apiutil.encrypted_pdf(), None, "encrypted"),
        "corrupt.pdf": (b"%PDF-1.7\ngarbage\n%%EOF", None, "corrupt"),
        "empty.pdf": (apiutil.pdf_with_pages(0), None, "corrupt"),
    }
    for name, (content, pages, problem) in cases.items():
        path = tmp_path / name
        path.write_bytes(content)
        probe = await probe_pdf(path)
        assert (probe.page_count, probe.problem) == (pages, problem), name


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("invoice.pdf", "invoice.pdf"),
        ("C:\\Users\\me\\Desktop\\scan 1.jpg", "scan 1.jpg"),
        ("../../etc/passwd", "passwd"),
        ("bad\x00name\u202e.pdf", "badname.pdf"),
        ("  lots   of   space.png ", "lots of space.png"),
        ("x" * 400 + ".pdf", "x" * 255),
        ("", None),
        (None, None),
        ("/", None),
    ],
)
def test_sanitize_file_name(raw: str | None, clean: str | None) -> None:
    assert sanitize_file_name(raw) == clean


async def test_idempotency_purge_function_deletes_only_expired(
    make_client: ClientFactory, app_db: Database, admin_db: Database
) -> None:
    org = await apiutil.create_api_org(admin_db)
    client = await make_client()
    for key in ("fresh", "stale"):
        response = await apiutil.upload(client, org.key, apiutil.pdf_with_pages(1), headers={"Idempotency-Key": key})
        assert response.status_code == 202
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            IdempotencyKey.__table__.update()
            .where(IdempotencyKey.organization_id == org.id, IdempotencyKey.key == "stale")
            .values(expires_at=clock.utcnow() - timedelta(minutes=1))
        )
    async with app_db.sessionmaker() as session, session.begin():  # the app role, no org scope needed
        purged = (await session.execute(text("SELECT purge_expired_idempotency_keys(now())"))).scalar_one()
    assert purged >= 1
    async with admin_db.sessionmaker() as session:
        keys = (
            (await session.execute(select(IdempotencyKey.key).where(IdempotencyKey.organization_id == org.id)))
            .scalars()
            .all()
        )
    assert keys == ["fresh"]


async def test_worker_consumes_process_extraction_jobs(make_client: ClientFactory, admin_db: Database) -> None:
    org = await apiutil.create_api_org(admin_db)
    settings = make_settings()
    response = await apiutil.upload(await make_client(settings), org.key, apiutil.pdf_with_pages(1))
    extraction_id = apiutil.extraction_uuid(response)
    await run_worker(settings, name="t", queues=["extract"], concurrency=1, wait=False, install_signal_handlers=False)
    async with admin_db.sessionmaker() as session:
        status = (
            await session.execute(
                text("SELECT status FROM procrastinate_jobs WHERE args->>'extraction_id' = :id"),
                {"id": str(extraction_id)},
            )
        ).scalar_one()
    assert status == "succeeded"
