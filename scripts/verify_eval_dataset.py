#!/usr/bin/env python3
"""Check evaluation cases before they are used, and before anything is committed.

    uv run python scripts/verify_eval_dataset.py                      # eval/benchmark (committed): strict
    uv run python scripts/verify_eval_dataset.py --local eval/golden  # a local corpus: structure only

Every case: exactly one supported document (by content, not extension); expected.json fits the case's
template (template.json, else the built-in named in case.json, default invoice). Strict mode (the
committed benchmark, since the repository is public) also requires source.json with an allowed origin
and licence, attribution for CC-BY, a matching sha256 of the document, and `expected_validation`
("pass" / "fail") agreeing with the rules engine. Documents of unverified licence (the SROIE receipts
fetched by scripts/fetch_eval_receipts.sh) are refused outright.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

from docextract import jsonutil
from docextract.extractions.sniff import SNIFF_BYTES, sniff
from docextract.templates.definition import TemplateDefinition
from docextract.templates.validation import conform, normalize, validate

ROOT = Path(__file__).resolve().parents[1]
BENCHMARK = ROOT / "eval" / "benchmark"
BUILTIN = ROOT / "templates" / "builtin"
ORIGINS = frozenset({"synthetic", "ai-generated", "external"})
LICENCES = frozenset({"project", "CC0-1.0", "CC-BY-4.0"})
REFUSED = ("SROIE",)


def _json(path: Path) -> Any:
    return jsonutil.loads(path.read_bytes()) if path.is_file() else None


def verify_case(case: Path, *, strict: bool) -> list[str]:
    problems: list[str] = []
    documents = sorted(case.glob("document.*"))
    if len(documents) != 1:
        return [f"{case.name}: expected exactly one document.*, found {[d.name for d in documents]}"]
    document = documents[0].read_bytes()
    kind = sniff(document[:SNIFF_BYTES])
    if kind is None:
        problems.append(f"{case.name}: {documents[0].name} is not a PDF, JPEG, PNG, WEBP or HEIC file")
    meta = _json(case / "case.json") or {}
    template = _json(case / "template.json") or _json(BUILTIN / f"{meta.get('template', 'invoice')}.json")
    if template is None:
        return [*problems, f"{case.name}: no template.json and no built-in {meta.get('template')!r}"]
    definition = TemplateDefinition.model_validate(template)
    expected = _json(case / "expected.json")
    passed: bool | None = None
    if expected is None:
        if not meta.get("failure_code"):
            problems.append(f"{case.name}: no expected.json (and no failure_code in case.json)")
    else:
        problems += [f"{case.name}: expected.json {problem}" for problem in conform(definition, expected)]
        if not problems:
            passed = validate(definition, normalize(definition, expected)).passed
    source = _json(case / "source.json")
    if not strict:
        declared = (source or {}).get("expected_validation")
        if declared in ("pass", "fail") and passed is not None and passed != (declared == "pass"):
            problems.append(f"{case.name}: rules say passed={passed}, source.json says {declared}")
        return problems
    if not isinstance(source, dict):
        return [*problems, f"{case.name}: source.json is required (origin, licence, sha256, expected_validation)"]
    text = jsonutil.dumps_str(source)
    if any(name in text for name in REFUSED):
        problems.append(f"{case.name}: {', '.join(REFUSED)} documents have an unverified licence: keep them local")
    if source.get("origin") not in ORIGINS:
        problems.append(f"{case.name}: origin must be one of {sorted(ORIGINS)}")
    if source.get("licence") not in LICENCES:
        problems.append(f"{case.name}: licence must be one of {sorted(LICENCES)}")
    if source.get("licence") == "CC-BY-4.0" and not source.get("attribution"):
        problems.append(f"{case.name}: CC-BY-4.0 needs an attribution")
    if source.get("origin") == "external" and not source.get("source_url"):
        problems.append(f"{case.name}: external documents need a source_url")
    if source.get("origin") in ("synthetic", "ai-generated") and source.get("fictional") is not True:
        problems.append(f"{case.name}: generated documents must be fictional (fictional: true)")
    if source.get("sha256") != hashlib.sha256(document).hexdigest():
        problems.append(f"{case.name}: sha256 in source.json does not match {documents[0].name}")
    declared = source.get("expected_validation")
    if declared not in ("pass", "fail"):
        problems.append(f"{case.name}: expected_validation must be pass or fail")
    elif passed is not None and passed != (declared == "pass"):
        problems.append(f"{case.name}: rules say passed={passed}, source.json says {declared}")
    return problems


def verify(directory: Path, *, strict: bool) -> tuple[int, list[str]]:
    if not directory.is_dir():
        return 0, [f"{directory} does not exist"]
    cases = sorted(path for path in directory.iterdir() if path.is_dir())
    problems = [problem for case in cases for problem in verify_case(case, strict=strict)]
    return len(cases), problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--local", type=Path, help="verify a local (never committed) corpus, structure only")
    args = parser.parse_args()
    directory, strict = (args.local, False) if args.local else (BENCHMARK, True)
    count, problems = verify(directory, strict=strict)
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)
    if problems or count == 0:
        print(f"{directory}: {len(problems)} problem(s) in {count} case(s)", file=sys.stderr)
        return 1
    print(f"OK: {count} cases in {directory}{' (strict)' if strict else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
