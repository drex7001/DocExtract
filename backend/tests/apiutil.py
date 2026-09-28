"""Helpers for public API (`/v1`) tests: organizations with API keys, multipart bodies with a chosen
part order, and small generated documents (PDFs with N pages, an encrypted PDF, image headers)."""

from __future__ import annotations

import io
import os
import struct
import uuid
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import text

from docextract import clock
from docextract.auth.api_keys import ALL_SCOPES, generate_key
from docextract.auth.models import ApiKey
from docextract.db.engine import Database
from docextract.ids import decode_public_id, uuid7
from docextract.orgs.models import Organization

from .conftest import unique_slug


@dataclass
class ApiOrg:
    id: uuid.UUID
    slug: str
    key: str  # live key with every scope
    key_id: uuid.UUID

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}


async def create_api_key(
    admin_db: Database,
    org_id: uuid.UUID,
    *,
    mode: str = "live",
    scopes: Sequence[str] = ALL_SCOPES,
    revoked: bool = False,
) -> tuple[str, uuid.UUID]:
    new = generate_key("test" if mode == "test" else "live")
    row = ApiKey(
        id=uuid7(),
        organization_id=org_id,
        name="tests",
        mode=mode,
        prefix=new.prefix,
        hash=new.hash,
        scopes=list(scopes),
        revoked_at=clock.utcnow() if revoked else None,
    )
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(row)
    return new.key, row.id


async def create_api_org(admin_db: Database, *, settings: dict[str, Any] | None = None) -> ApiOrg:
    org = Organization(id=uuid7(), name="API Org", slug=unique_slug("api"), settings=settings or {})
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(org)
    key, key_id = await create_api_key(admin_db, org.id)
    return ApiOrg(org.id, org.slug, key, key_id)


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


# ---- multipart -----------------------------------------------------------------------------------

Part = tuple[str, str | None, str | None, bytes]  # name, filename, content type, body


def multipart(parts: Sequence[Part], boundary: str = "dx-test-boundary-7f3a") -> tuple[bytes, str]:
    """A multipart/form-data body with parts in exactly the given order."""
    out = io.BytesIO()
    for name, filename, content_type, body in parts:
        out.write(f"--{boundary}\r\n".encode())
        disposition = f'form-data; name="{name}"'
        if filename is not None:
            disposition += f'; filename="{filename}"'
        out.write(f"Content-Disposition: {disposition}\r\n".encode())
        if content_type is not None:
            out.write(f"Content-Type: {content_type}\r\n".encode())
        out.write(b"\r\n" + body + b"\r\n")
    out.write(f"--{boundary}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={boundary}"


async def upload(
    client: httpx.AsyncClient,
    key: str,
    content: bytes,
    *,
    filename: str = "invoice.pdf",
    content_type: str = "application/pdf",
    fields: dict[str, str] | None = None,
    file_first: bool = False,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    field_parts: list[Part] = [(name, None, None, value.encode()) for name, value in (fields or {}).items()]
    file_part: Part = ("file", filename, content_type, content)
    parts = [file_part, *field_parts] if file_first else [*field_parts, file_part]
    body, multipart_type = multipart(parts)
    return await client.post(
        "/v1/extractions", content=body, headers={**bearer(key), "Content-Type": multipart_type, **(headers or {})}
    )


def extraction_uuid(response: httpx.Response) -> uuid.UUID:
    return decode_public_id("ext", response.json()["id"])


async def jobs_for(admin_db: Database, extraction_id: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
    async with admin_db.sessionmaker() as session:
        rows = await session.execute(
            text("SELECT task_name, args FROM procrastinate_jobs WHERE args->>'extraction_id' = :id"),
            {"id": str(extraction_id)},
        )
        return [(row.task_name, row.args) for row in rows]


# ---- documents -----------------------------------------------------------------------------------


def _pdf(objects: list[bytes], trailer_extra: bytes = b"") -> bytes:
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(
        b"trailer\n<< /Size %d /Root 1 0 R %s>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, trailer_extra, xref)
    )
    return out.getvalue()


def _page_objects(pages: int) -> list[bytes]:
    kids = b" ".join(b"%d 0 R" % (3 + index) for index in range(pages))
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, pages)]
    return objects + [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>"] * pages


def pdf_with_pages(pages: int) -> bytes:
    return _pdf(_page_objects(pages))


def encrypted_pdf(pages: int = 2) -> bytes:
    """Standard security handler whose /U doesn't match the empty password: PDFium reports a
    password error, exactly like a real password-protected file."""
    objects = _page_objects(pages)
    random_hex = os.urandom(32).hex().encode()
    objects.append(b"<< /Filter /Standard /V 2 /R 3 /Length 128 /P -44 /O <%s> /U <%s> >>" % (random_hex, random_hex))
    trailer = b"/Encrypt %d 0 R /ID [<%s> <%s>] " % (
        len(objects),
        os.urandom(16).hex().encode(),
        os.urandom(16).hex().encode(),
    )
    return _pdf(objects, trailer)


def png_bytes() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b"\x00\xff\xff\xff"))
        + chunk(b"IEND", b"")
    )


JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\x00" * 64 + b"\xff\xd9"
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 \x18\x00\x00\x00" + b"\x00" * 24
HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64
AVIF = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1miaf" + b"\x00" * 64
