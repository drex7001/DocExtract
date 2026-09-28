"""Magic-byte sniffing of uploads (ARCHITECTURE.md §17; hand-rolled, D-009). The declared
Content-Type and file name are never trusted: the stored type and extension come from the bytes.

Supported (§1.2): PDF, JPEG, PNG, WEBP, HEIC/HEIF (HEVC brands; AVIF is not supported).
"""

from __future__ import annotations

from dataclasses import dataclass

# PDF readers accept a header anywhere in the first 1 KB (junk before `%PDF-` happens in the wild).
SNIFF_BYTES = 1024
_HEIC_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1"})
_AVIF_BRANDS = frozenset({b"avif", b"avis"})


@dataclass(frozen=True)
class FileKind:
    mime: str
    extension: str

    @property
    def is_pdf(self) -> bool:
        return self.mime == "application/pdf"


PDF = FileKind("application/pdf", "pdf")
JPEG = FileKind("image/jpeg", "jpg")
PNG = FileKind("image/png", "png")
WEBP = FileKind("image/webp", "webp")
HEIC = FileKind("image/heic", "heic")


def _heif_brands(head: bytes) -> set[bytes]:
    box_size = int.from_bytes(head[:4], "big")
    if head[4:8] != b"ftyp" or box_size < 16:
        return set()
    end = min(box_size, len(head))
    compatible = {head[offset : offset + 4] for offset in range(16, end - 3, 4)}
    return {head[8:12], *compatible}


def sniff(head: bytes) -> FileKind | None:
    """The file kind from its first bytes (pass at least SNIFF_BYTES when available)."""
    if b"%PDF-" in head[:SNIFF_BYTES]:
        return PDF
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return WEBP
    brands = _heif_brands(head)
    if brands & _HEIC_BRANDS and not brands & _AVIF_BRANDS:
        return HEIC
    return None
