"""Verify local golden-set completeness, provenance, and expected validation state."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from docextract.templates.definition import TemplateDefinition
from docextract.templates.validation import normalize, validate


ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "eval" / "golden"
EXPECTED_INVALID = {
    "06-required-fields-missing",
    "07-total-mismatch-review",
    "08-due-date-before-issue",
    "11-handwritten-photo-review",
}


def main() -> None:
    cases = sorted(path for path in GOLDEN.iterdir() if path.is_dir())
    formats: dict[str, int] = {"pdf": 0, "jpg": 0, "heic": 0}
    real_cases = 0
    for case in cases:
        documents = [path for path in case.iterdir() if path.name.startswith("document.")]
        if len(documents) != 1:
            raise ValueError(f"{case.name}: expected exactly one document, got {documents}")
        suffix = documents[0].suffix.removeprefix(".")
        if suffix not in formats:
            raise ValueError(f"{case.name}: unsupported document extension {suffix}")
        formats[suffix] += 1
        for name in ("expected.json", "template.json", "source.json"):
            if not (case / name).is_file() or not (case / name).read_text().strip():
                raise ValueError(f"{case.name}: missing or blank {name}")
        definition = TemplateDefinition.model_validate(json.loads((case / "template.json").read_text()))
        data = json.loads((case / "expected.json").read_text(), parse_float=Decimal)
        report = validate(definition, normalize(definition, data))
        expected_valid = case.name not in EXPECTED_INVALID
        if report.passed != expected_valid:
            raise ValueError(f"{case.name}: validation passed={report.passed}, expected {expected_valid}")
        if (case / "source.json").read_text().find("ICDAR2019 SROIE") >= 0:
            real_cases += 1
    if len(cases) < 60 or real_cases < 50:
        raise ValueError(f"insufficient corpus: {len(cases)} cases, {real_cases} real receipts")
    if not all(formats.values()):
        raise ValueError(f"format coverage incomplete: {formats}")
    print(f"OK: {len(cases)} cases; {real_cases} real; formats={formats}")


if __name__ == "__main__":
    main()
