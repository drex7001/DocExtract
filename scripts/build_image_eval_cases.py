"""Create deterministic camera and handwriting evaluation fixtures."""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "golden"
TEMPLATE = json.loads((ROOT / "templates" / "builtin" / "invoice.json").read_text())
FONT = "/System/Library/Fonts/Supplemental/Bradley Hand Bold.ttf"


def save(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n")


def data() -> dict[str, object]:
    return {"invoice_number":"HW-2026-01","invoice_date":"2026-09-21","due_date":"2026-10-21","currency":"USD","vendor":{"name":"Juniper Repairs","tax_id":None,"address":"14 Cedar Lane, Austin, TX 78701"},"buyer":{"name":"Demo Customer","tax_id":None,"address":None},"line_items":[{"description":"Pump repair","quantity":2,"unit_price":45.00,"amount":90.00},{"description":"Parts","quantity":1,"unit_price":15.00,"amount":15.00}],"subtotal":105.00,"discount_total":None,"tax_total":8.40,"total":113.40}


def receipt() -> Image.Image:
    image = Image.new("RGB", (1240, 1754), "#6f5b4a")
    page = Image.new("RGB", (870, 1380), "#fffdf4")
    draw = ImageDraw.Draw(page)
    hand = ImageFont.truetype(FONT, 46)
    title = ImageFont.truetype(FONT, 68)
    rows = [
        ("INVOICE", title), ("Juniper Repairs", hand), ("14 Cedar Lane, Austin TX 78701", hand), ("Invoice: HW-2026-01", hand),
        ("Date: 2026-09-21     Due: 2026-10-21", hand), ("", hand), ("Pump repair    2 x $45.00      $90.00", hand),
        ("Parts           1 x $15.00      $15.00", hand), ("", hand), ("Subtotal                         $105.00", hand),
        ("Tax                                $8.40", hand), ("TOTAL                            $113.40", title),
    ]
    y = 92
    for text, font in rows:
        draw.text((62, y), text, font=font, fill="#174a86")
        y += 102 if text else 42
    draw.line((58, 700, 805, 700), fill="#174a86", width=3)
    page = page.rotate(-2.2, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="#6f5b4a")
    image.paste(page, ((1240 - page.width) // 2, (1754 - page.height) // 2))
    return image


def create_case(name: str, image: Image.Image, focus: str) -> None:
    case = OUT / name
    case.mkdir(parents=True, exist_ok=True)
    image.save(case / "document.jpg", quality=88, optimize=True)
    save(case / "template.json", TEMPLATE)
    save(case / "expected.json", data())
    save(case / "source.json", {"source":"synthetic deterministic handwritten/camera fixture","focus":focus,"expected_outcome":"validated extraction"})


def build() -> None:
    base = receipt()
    create_case("22-handwritten-ground-truth-jpg", base, "handwriting with complete known ground truth")
    create_case("23-handwritten-rotated-jpg", base.rotate(90, expand=True, fillcolor="#6f5b4a"), "90-degree rotation")
    create_case("24-handwritten-low-light-jpg", ImageEnhance.Brightness(base).enhance(0.42), "underexposed phone photo")
    create_case("25-handwritten-motion-blur-jpg", base.filter(ImageFilter.GaussianBlur(1.5)), "mild motion blur")
    create_case("26-handwritten-low-resolution-jpg", base.resize((465, 657)).resize(base.size), "low-resolution camera upload")
    create_case("27-handwritten-high-compression-jpg", base, "JPEG compression; file is re-encoded at quality 28")
    (OUT / "27-handwritten-high-compression-jpg" / "document.jpg").unlink()
    base.save(OUT / "27-handwritten-high-compression-jpg" / "document.jpg", quality=28, optimize=True)


if __name__ == "__main__":
    build()
