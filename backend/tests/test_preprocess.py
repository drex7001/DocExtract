"""Preprocessing (Appendix C.1 steps 3-5): text-layer quality, rendering caps, image normalization,
orientation detection, and the input route — on the seed fixtures and generated documents."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from docextract.pipeline import preprocess as preprocess_module
from docextract.pipeline.preprocess import (
    LOW_DETAIL_LONG_EDGE,
    MAX_LONG_EDGE,
    Prepared,
    PreprocessError,
    preprocess,
    text_quality,
)

from . import apiutil, pipelineutil

FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOOD_TEXT = "INVOICE INV-2026-0419 Acme Supplies Ltd, 12 Main St. Total due USD 165.20. Thank you."


def _jpeg_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "JPEG"
        return image.size


@pytest.mark.parametrize(
    ("case", "route"),
    [
        ("born-digital", "text"),
        ("credit-note", "text"),
        ("comma-decimal", "text"),
        ("injected-instructions", "text"),
        ("scan-no-text-layer", "image"),
        ("broken-text-layer", "image"),
    ],
)
async def test_seed_pdfs_take_the_expected_route(case: str, route: str) -> None:
    prepared = await preprocess(pipelineutil.seed_document(case), "application/pdf")
    assert prepared.route == route
    assert prepared.page_count == 1
    page = prepared.pages[0]
    assert max(_jpeg_size(page.image)) == MAX_LONG_EDGE  # A4 at 200 DPI is 1654 x 2339: capped
    sent = prepared.inputs()[0]
    if route == "text":
        assert page.text_ok
        assert sent.text is not None
        assert sent.detail == "low"
        assert page.low_image is not None
        assert max(_jpeg_size(page.low_image)) == LOW_DETAIL_LONG_EDGE
    else:
        assert not page.text_ok
        assert sent.text is None
        assert sent.detail == "high"


async def test_the_born_digital_text_layer_is_extracted() -> None:
    prepared = await preprocess(pipelineutil.seed_document("born-digital"), "application/pdf")
    text = prepared.pages[0].text or ""
    assert "INV-2026-0419" in text
    assert "USD 165.20" in text


async def test_an_encrypted_pdf_fails() -> None:
    with pytest.raises(PreprocessError) as failed:
        await preprocess(pipelineutil.seed_document("encrypted-pdf"), "application/pdf")
    assert failed.value.code == "pdf_encrypted"
    with pytest.raises(PreprocessError) as failed:
        await preprocess(apiutil.encrypted_pdf(), "application/pdf")
    assert failed.value.code == "pdf_encrypted"


@pytest.mark.parametrize(
    "document",
    [
        b"%PDF-1.7\nthis is not a pdf at all",
        apiutil._pdf([b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [] /Count 0 >>"]),
    ],
)
async def test_corrupt_or_empty_pdfs_fail(document: bytes) -> None:
    with pytest.raises(PreprocessError) as failed:
        await preprocess(document, "application/pdf")
    assert failed.value.code == "pdf_corrupt"


async def test_more_than_ten_pages_fail() -> None:
    with pytest.raises(PreprocessError) as failed:
        await preprocess(apiutil.pdf_with_pages(11), "application/pdf")
    assert failed.value.code == "too_many_pages"


async def test_a_mixed_document_and_odd_page_sizes() -> None:
    text_page = b"BT /F1 11 Tf 1 0 0 1 40 100 Tm (" + GOOD_TEXT.encode() + b") Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 5000 200] /Resources << /Font << /F1 5 0 R >> >> "
        b"/Contents 6 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text_page), text_page),
    ]
    prepared = await preprocess(apiutil._pdf(objects), "application/pdf")
    assert prepared.route == "mixed"
    wide, blank = prepared.pages
    assert wide.text_ok
    assert not blank.text_ok
    assert (wide.width, wide.height) == (2000, 80)  # a 5000 x 200 pt page is capped at 2,000 px
    assert (blank.width, blank.height) == (1546, 2000)  # letter at 200 DPI is 1700 x 2200: capped


def test_text_quality_rules() -> None:
    assert text_quality(GOOD_TEXT) == (True, None)
    assert text_quality("Total 12.50")[1] == "fewer than 50 characters"
    assert text_quality(GOOD_TEXT + " (cid:12)(cid:40)")[1] == "(cid:) artefacts"
    assert text_quality(GOOD_TEXT + " ��")[1] == "runs of U+FFFD replacement characters"
    private_use = "".join(chr(0xE000 + index) for index in range(60))
    ok, reason = text_quality(GOOD_TEXT[:40] + private_use)
    assert not ok
    assert reason is not None
    assert "printable" in reason
    controls = "".join(chr(code) for code in range(1, 9)) * 10
    assert not text_quality(GOOD_TEXT[:40] + controls)[0]
    assert text_quality(GOOD_TEXT + " �")[0]  # a single replacement character is tolerated


def _encode(image: Image.Image, fmt: str, **options: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **options)
    return buffer.getvalue()


def _no_tesseract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preprocess_module, "tesseract_available", lambda: False)


async def test_exif_orientation_is_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_tesseract(monkeypatch)
    image = Image.new("RGB", (300, 100), "white")
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways: displayed rotated 90° clockwise
    prepared = await preprocess(_encode(image, "JPEG", exif=exif), "image/jpeg")
    assert prepared.route == "image"
    assert (prepared.pages[0].width, prepared.pages[0].height) == (100, 300)


async def test_images_are_normalized_to_rgb_jpeg_within_the_size_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_tesseract(monkeypatch)
    rgba = Image.new("RGBA", (4000, 1000), (255, 0, 0, 128))
    prepared: Prepared = await preprocess(_encode(rgba, "PNG"), "image/png")
    assert _jpeg_size(prepared.pages[0].image) == (2000, 500)
    webp = await preprocess(_encode(Image.new("L", (120, 80), 200), "WEBP"), "image/webp")
    assert _jpeg_size(webp.pages[0].image) == (120, 80)


async def test_heic_is_decoded_with_pi_heif(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_tesseract(monkeypatch)
    prepared = await preprocess((FIXTURES / "sample.heic").read_bytes(), "image/heic")
    assert _jpeg_size(prepared.pages[0].image) == (320, 200)


async def test_images_over_60_megapixels_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_tesseract(monkeypatch)
    huge = _encode(Image.new("1", (8000, 7600)), "PNG")  # 60.8 MP, a few KB compressed
    with pytest.raises(PreprocessError) as failed:
        await preprocess(huge, "image/png")
    assert failed.value.code == "image_unreadable"
    assert "megapixels" in failed.value.message


async def test_unreadable_images_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    _no_tesseract(monkeypatch)
    with pytest.raises(PreprocessError) as failed:
        await preprocess(apiutil.JPEG, "image/jpeg")
    assert failed.value.code == "image_unreadable"


@pytest.mark.requires_tesseract
async def test_a_rotated_photo_is_turned_upright() -> None:
    prepared = await preprocess(pipelineutil.seed_document("rotated-photo"), "image/jpeg")
    page = prepared.pages[0]
    assert page.rotation == 90
    assert (page.width, page.height) == (1400, 1000)  # landscape again, as written


@pytest.mark.requires_tesseract
async def test_orientation_is_not_changed_when_unsure() -> None:
    blank = _encode(Image.new("RGB", (600, 400), "white"), "JPEG")
    prepared = await preprocess(blank, "image/jpeg")
    assert prepared.pages[0].rotation == 0
