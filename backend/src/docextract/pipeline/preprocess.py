"""Preprocessing (Appendix C.1 steps 2-5): the original document → page images (+ text layers) and the
input route.

- **PDF** (pypdfium2, under the process-wide lock, D-020): encrypted → `pdf_encrypted`, unreadable →
  `pdf_corrupt`, more than 10 pages → `too_many_pages`. Per page the text layer is checked for
  quality (≥ 50 non-whitespace characters, ≥ 85 % printable — private-use and control characters count
  as non-printable (D-020) — no `(cid:` artefacts, no runs of U+FFFD) and the page is rendered at
  200 DPI with the long edge capped at 2,000 px (the render cap of §17 for odd page sizes too).
- **Images** (Pillow, pi-heif for HEIC): > 60 MP or unreadable → `image_unreadable`; EXIF transpose,
  Tesseract orientation detection (rotate at confidence ≥ 2.0; skipped when Tesseract is missing),
  long edge ≤ 2,000 px, JPEG quality 85.
- **Route**: `text` when every page's text layer passes, `image` when none does, `mixed` otherwise.
  Text pages are sent as text + a low-detail image, image pages as a high-detail image (step 5).

Everything CPU-bound runs in a worker thread.
"""

from __future__ import annotations

import asyncio
import io
import re
import shutil
import unicodedata
import warnings
from dataclasses import dataclass
from typing import Literal

import pi_heif
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from PIL import Image, ImageOps, UnidentifiedImageError

from docextract.extractions.upload import MAX_PAGES
from docextract.llm.base import PageInput
from docextract.logs import get_logger
from docextract.pdf import PDFIUM_LOCK

log = get_logger("docextract.pipeline.preprocess")

RENDER_DPI = 200
MAX_LONG_EDGE = 2000
LOW_DETAIL_LONG_EDGE = 768
JPEG_QUALITY = 85
MAX_IMAGE_PIXELS = 60_000_000
OSD_MIN_CONFIDENCE = 2.0
OSD_TIMEOUT_S = 30
TEXT_MIN_CHARS = 50
TEXT_MIN_PRINTABLE = 0.85
_REPLACEMENT_RUN = re.compile("�{2,}")
_NON_PRINTABLE_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cn", "Cs"})

Route = Literal["text", "image", "mixed"]

pi_heif.register_heif_opener()
# Pillow's own decompression-bomb guard, as a backstop to the explicit size check below.
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


class PreprocessError(Exception):
    """A deterministic problem with the document itself: the extraction fails with `code`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PreparedPage:
    number: int
    image: bytes  # JPEG, long edge ≤ 2,000 px: stored as pages/pNNN.jpg, sent for image pages
    width: int
    height: int
    text: str | None = None  # the PDF text layer as extracted (stored as text/pNNN.txt)
    text_ok: bool = False  # passed the quality check: sent as text + a low-detail image
    low_image: bytes | None = None
    rotation: int = 0  # degrees turned by orientation detection (images)

    def as_input(self) -> PageInput:
        if self.text_ok and self.text is not None:
            return PageInput(self.number, text=self.text, image=self.low_image or self.image, detail="low")
        return PageInput(self.number, image=self.image, detail="high")


@dataclass(frozen=True)
class Prepared:
    pages: tuple[PreparedPage, ...]
    route: Route

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def inputs(self) -> tuple[PageInput, ...]:
        return tuple(page.as_input() for page in self.pages)


def text_quality(text: str) -> tuple[bool, str | None]:
    """Whether a PDF text layer is trustworthy enough to send as text; else why not."""
    visible = [char for char in text if not char.isspace()]
    if len(visible) < TEXT_MIN_CHARS:
        return False, f"fewer than {TEXT_MIN_CHARS} characters"
    if "(cid:" in text:
        return False, "(cid:) artefacts"
    if _REPLACEMENT_RUN.search(text):
        return False, "runs of U+FFFD replacement characters"
    printable = sum(
        1 for char in visible if char != "�" and unicodedata.category(char) not in _NON_PRINTABLE_CATEGORIES
    )
    if printable / len(visible) < TEXT_MIN_PRINTABLE:
        return False, f"only {printable * 100 // len(visible)} % printable characters"
    return True, None


def _jpeg(image: Image.Image, long_edge: int = MAX_LONG_EDGE) -> tuple[bytes, int, int]:
    if max(image.size) > long_edge:
        image = image.copy()
        image.thumbnail((long_edge, long_edge), Image.Resampling.LANCZOS)
    if image.mode != "RGB":
        image = image.convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return buffer.getvalue(), image.width, image.height


def _route(pages: list[PreparedPage]) -> Route:
    passing = sum(page.text_ok for page in pages)
    if passing == len(pages):
        return "text"
    return "image" if passing == 0 else "mixed"


# ---- PDF ---------------------------------------------------------------------------------------------


def _render_pdf(data: bytes) -> list[tuple[str, Image.Image]]:
    with PDFIUM_LOCK:
        try:
            document = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as exc:
            if exc.err_code in (pdfium_c.FPDF_ERR_PASSWORD, pdfium_c.FPDF_ERR_SECURITY):
                raise PreprocessError("pdf_encrypted", "The PDF is password-protected.") from None
            raise PreprocessError("pdf_corrupt", "The PDF could not be read.") from None
        try:
            count = len(document)
            if count == 0:
                raise PreprocessError("pdf_corrupt", "The PDF has no pages.")
            if count > MAX_PAGES:
                raise PreprocessError("too_many_pages", f"The PDF has {count} pages; at most {MAX_PAGES} are allowed.")
            rendered: list[tuple[str, Image.Image]] = []
            for index in range(count):
                page = document[index]
                try:
                    textpage = page.get_textpage()
                    try:
                        text = textpage.get_text_bounded()
                    finally:
                        textpage.close()
                    width, height = page.get_size()
                    if width <= 0 or height <= 0:
                        raise PreprocessError("pdf_corrupt", f"Page {index + 1} has no size.")
                    scale = min(RENDER_DPI / 72, MAX_LONG_EDGE / max(width, height))
                    bitmap = page.render(scale=scale)
                    try:
                        image = bitmap.to_pil().convert("RGB")  # a copy, independent of the bitmap
                    finally:
                        bitmap.close()
                finally:
                    page.close()
                rendered.append((text, image))
            return rendered
        except pdfium.PdfiumError:
            raise PreprocessError("pdf_corrupt", "The PDF could not be rendered.") from None
        finally:
            document.close()


def _prepare_pdf(data: bytes) -> Prepared:
    pages: list[PreparedPage] = []
    for number, (text, image) in enumerate(_render_pdf(data), start=1):
        ok, reason = text_quality(text)
        if not ok and text.strip():
            log.info("text_layer_rejected", page=number, reason=reason)
        jpeg, width, height = _jpeg(image)
        low = _jpeg(image, LOW_DETAIL_LONG_EDGE)[0] if ok else None
        pages.append(PreparedPage(number, jpeg, width, height, text=text, text_ok=ok, low_image=low))
    return Prepared(tuple(pages), _route(pages))


# ---- Images ------------------------------------------------------------------------------------------


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def detect_rotation(image: Image.Image) -> tuple[int, float]:
    """Tesseract OSD: (degrees counter-clockwise the page is turned, confidence); (0, 0) when unsure."""
    import pytesseract

    try:
        osd = pytesseract.image_to_osd(
            image.convert("L"), config="--psm 0", output_type=pytesseract.Output.DICT, timeout=OSD_TIMEOUT_S
        )
    except (pytesseract.TesseractError, RuntimeError) as exc:  # too little text, timeout
        log.info("orientation_undetected", error=str(exc)[:200])
        return 0, 0.0
    return int(osd.get("rotate", 0)) % 360, float(osd.get("orientation_conf", 0.0))


def _prepare_image(data: bytes) -> Prepared:
    image: Image.Image
    try:
        with warnings.catch_warnings():  # the explicit check below gives the clearer error
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise PreprocessError(
                "image_unreadable", f"The image is larger than {MAX_IMAGE_PIXELS // 1_000_000} megapixels."
            )
        image.seek(0)  # animated WEBP / image sequences: the first frame
        image.load()
        image = ImageOps.exif_transpose(image) or image
        image = image.convert("RGB")
    except PreprocessError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, SyntaxError) as exc:
        log.info("image_unreadable", error=str(exc)[:200])
        raise PreprocessError("image_unreadable", "The image could not be read.") from None
    rotation = 0
    if tesseract_available():
        probe = image.copy()
        probe.thumbnail((MAX_LONG_EDGE, MAX_LONG_EDGE))
        degrees, confidence = detect_rotation(probe)
        if degrees and confidence >= OSD_MIN_CONFIDENCE:
            image = image.rotate(-degrees, expand=True)
            rotation = degrees
    else:
        log.warning("tesseract_missing", message="orientation detection skipped (install tesseract-ocr-osd)")
    jpeg, width, height = _jpeg(image)
    page = PreparedPage(1, jpeg, width, height, rotation=rotation)
    return Prepared((page,), "image")


async def preprocess(data: bytes, mime: str) -> Prepared:
    if mime == "application/pdf":
        return await asyncio.to_thread(_prepare_pdf, data)
    return await asyncio.to_thread(_prepare_image, data)
