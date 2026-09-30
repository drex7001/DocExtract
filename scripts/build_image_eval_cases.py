#!/usr/bin/env python3
"""Generate the handwritten / phone-camera cases (22-28) of the committed benchmark in eval/benchmark/.

One fictional handwritten invoice, then degraded copies: rotated 90 degrees, underexposed, blurred,
low resolution, heavy JPEG compression, and HEIC. Everything in expected.json is written on the page.
Needs macOS for regeneration (the Bradley Hand font, and `sips` for the HEIC copy); the generated
files are committed, so nobody else has to run it:

    uv run python scripts/build_image_eval_cases.py
    uv run python scripts/verify_eval_dataset.py
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import orjson
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "benchmark"
INVOICE_TEMPLATE = ROOT / "templates" / "builtin" / "invoice.json"
FONT = Path("/System/Library/Fonts/Supplemental/Bradley Hand Bold.ttf")
INK = "#174a86"
TABLE = "#6f5b4a"
PAPER = "#fffdf4"

EXPECTED: dict[str, Any] = {
    "invoice_number": "HW-2026-01",
    "invoice_date": "2026-09-21",
    "due_date": "2026-10-21",
    "currency": "USD",
    "vendor": {"name": "Juniper Repairs", "tax_id": None, "address": "14 Cedar Lane, Austin TX 78701"},
    "buyer": {"name": "Demo Customer", "tax_id": None, "address": None},
    "line_items": [
        {"description": "Pump repair", "quantity": 2, "unit_price": Decimal("45.00"), "amount": Decimal("90.00")},
        {"description": "Parts", "quantity": 1, "unit_price": Decimal("15.00"), "amount": Decimal("15.00")},
    ],
    "subtotal": Decimal("105.00"),
    "discount_total": None,
    "tax_total": Decimal("8.40"),
    "total": Decimal("113.40"),
}


def dump(path: Path, value: Any) -> None:
    fragment = lambda item: orjson.Fragment(str(item))  # noqa: E731 - Decimals verbatim
    path.write_bytes(orjson.dumps(value, default=fragment, option=orjson.OPT_INDENT_2) + b"\n")


def handwritten_invoice() -> Image.Image:
    """A sheet of paper on a table, slightly turned; every value fits inside the paper."""
    width, height = 900, 1380
    page = Image.new("RGB", (width, height), PAPER)
    draw = ImageDraw.Draw(page)
    hand = ImageFont.truetype(str(FONT), 42)
    title = ImageFont.truetype(str(FONT), 64)
    left, right = 60, width - 60
    y = 80

    def line(text: str, amount: str | None = None, font: ImageFont.FreeTypeFont = hand, gap: int = 74) -> None:
        nonlocal y
        draw.text((left, y), text, font=font, fill=INK)
        if amount is not None:
            draw.text((right - draw.textlength(amount, font=font), y), amount, font=font, fill=INK)
        y += gap

    line("INVOICE", font=title, gap=110)
    line("Juniper Repairs")
    line("14 Cedar Lane, Austin TX 78701")
    line("Bill to: Demo Customer", gap=96)
    line("Invoice: HW-2026-01")
    line("Date: 2026-09-21")
    line("Due: 2026-10-21", gap=100)
    line("Pump repair  2 x $45.00", "$90.00")
    line("Parts  1 x $15.00", "$15.00", gap=40)
    draw.line((left, y, right, y), fill=INK, width=3)
    y += 40
    line("Subtotal", "$105.00")
    line("Tax", "$8.40")
    line("TOTAL (USD)", "$113.40", font=title)
    turned = page.rotate(-2.2, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=TABLE)
    photo = Image.new("RGB", (1240, 1754), TABLE)
    photo.paste(turned, ((photo.width - turned.width) // 2, (photo.height - turned.height) // 2))
    return photo


def write_case(name: str, image: Image.Image, focus: str, *, quality: int = 88) -> Path:
    directory = OUT / name
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)
    image.save(directory / "document.jpg", quality=quality, optimize=True)
    finish(directory, "document.jpg", focus)
    return directory


def finish(directory: Path, document: str, focus: str) -> None:
    shutil.copyfile(INVOICE_TEMPLATE, directory / "template.json")
    dump(directory / "expected.json", EXPECTED)
    dump(
        directory / "source.json",
        {
            "origin": "synthetic",
            "generator": "scripts/build_image_eval_cases.py (Pillow, macOS Bradley Hand font)",
            "licence": "project",
            "fictional": True,
            "focus": focus,
            "expected_validation": "pass",
            "sha256": hashlib.sha256((directory / document).read_bytes()).hexdigest(),
        },
    )
    print(f"wrote {directory.relative_to(ROOT)}")


def build() -> None:
    if not FONT.is_file():
        sys.exit(f"{FONT} not found: this generator needs macOS (the outputs are committed)")
    base = handwritten_invoice()
    ground_truth = write_case("22-handwritten-ground-truth-jpg", base, "handwriting with complete known ground truth")
    write_case("23-handwritten-rotated-jpg", base.rotate(90, expand=True, fillcolor=TABLE), "photo turned 90 degrees")
    write_case("24-handwritten-low-light-jpg", ImageEnhance.Brightness(base).enhance(0.42), "underexposed phone photo")
    write_case("25-handwritten-motion-blur-jpg", base.filter(ImageFilter.GaussianBlur(1.5)), "mild blur")
    write_case(
        "26-handwritten-low-resolution-jpg",
        base.resize((465, 657), Image.Resampling.LANCZOS).resize(base.size),
        "low-resolution camera upload",
    )
    write_case("27-handwritten-high-compression-jpg", base, "heavy JPEG compression (quality 28)", quality=28)
    heic = OUT / "28-handwritten-ground-truth-heic"
    if heic.exists():
        shutil.rmtree(heic)
    heic.mkdir()
    sips = ["/usr/bin/sips", "-s", "format", "heic", str(ground_truth / "document.jpg")]
    subprocess.run(  # noqa: S603 - fixed arguments
        [*sips, "--out", str(heic / "document.heic")],
        check=True,
        capture_output=True,
    )
    finish(heic, "document.heic", "HEIC photo (converted with macOS sips)")


if __name__ == "__main__":
    build()
