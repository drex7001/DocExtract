"""PDFium access (pypdfium2). PDFium is not thread-safe, so every call in the process goes through
`PDFIUM_LOCK` in a worker thread (D-020). The upload counts pages here; the M4 pipeline renders pages
through the same lock.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

PDFIUM_LOCK = threading.Lock()

PdfProblem = Literal["encrypted", "corrupt"]


@dataclass(frozen=True)
class PdfProbe:
    page_count: int | None  # None when the document can't be opened
    problem: PdfProblem | None = None


def _probe(path: Path) -> PdfProbe:
    with PDFIUM_LOCK:
        try:
            document = pdfium.PdfDocument(path)  # reads the header, xref and page tree only
        except pdfium.PdfiumError as exc:
            encrypted = exc.err_code in (pdfium_c.FPDF_ERR_PASSWORD, pdfium_c.FPDF_ERR_SECURITY)
            return PdfProbe(None, "encrypted" if encrypted else "corrupt")
        try:
            pages = len(document)
        finally:
            document.close()
    return PdfProbe(pages) if pages > 0 else PdfProbe(None, "corrupt")


async def probe_pdf(path: Path) -> PdfProbe:
    """Page count of the PDF at `path`, or why it can't be opened (encrypted / corrupt)."""
    return await asyncio.to_thread(_probe, path)
