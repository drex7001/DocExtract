"""The committed benchmark (eval/benchmark/): provenance and label checks (scripts/verify_eval_dataset.py),
every document goes through preprocessing, and the eval harness scores the labels themselves perfectly."""

from __future__ import annotations

import copy
import importlib.util
import json
import shutil
from pathlib import Path
from types import ModuleType

import pytest

from docextract.cli import default_cases_dir
from docextract.config import SEED_FIXTURES_DIR, TEMPLATES_DIR
from docextract.evaluation import CaseResult, compare, load_cases
from docextract.extractions.sniff import SNIFF_BYTES, sniff
from docextract.pipeline.preprocess import preprocess

ROOT = Path(__file__).resolve().parents[2]
BENCHMARK = ROOT / "eval" / "benchmark"


def _verifier() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_eval_dataset", ROOT / "scripts" / "verify_eval_dataset.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_benchmark_is_publishable_and_labels_agree_with_the_rules() -> None:
    count, problems = _verifier().verify(BENCHMARK, strict=True)
    assert problems == []
    assert count >= 16
    documents = {next(case.glob("document.*")).suffix for case in BENCHMARK.iterdir() if case.is_dir()}
    assert documents >= {".pdf", ".jpg", ".heic"}
    outcomes = {
        json.loads((case / "source.json").read_text())["expected_validation"]
        for case in BENCHMARK.iterdir()
        if case.is_dir()
    }
    assert outcomes == {"pass", "fail"}


def _copy(tmp_path: Path, case: str) -> Path:
    target = tmp_path / "cases" / case
    shutil.copytree(BENCHMARK / case, target)
    return target


def _edit_source(case: Path, **changes: object) -> None:
    source = json.loads((case / "source.json").read_text())
    source.update(changes)
    (case / "source.json").write_text(json.dumps(source))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"source_dataset": "ICDAR2019 SROIE"}, "unverified licence"),
        ({"sha256": "0" * 64}, "sha256"),
        ({"expected_validation": "fail"}, "rules say passed=True"),
        ({"licence": "CC-BY-NC-4.0"}, "licence must be one of"),
        ({"licence": "CC-BY-4.0"}, "needs an attribution"),
        ({"fictional": False}, "must be fictional"),
        ({"origin": "external"}, "need a source_url"),
    ],
)
def test_the_verifier_refuses_what_must_not_be_published(
    tmp_path: Path, changes: dict[str, object], message: str
) -> None:
    case = _copy(tmp_path, "01-standard-b2b-invoice")
    _edit_source(case, **changes)
    _, problems = _verifier().verify(case.parent, strict=True)
    assert any(message in problem for problem in problems), problems


def test_the_verifier_checks_structure_in_local_mode_too(tmp_path: Path) -> None:
    case = _copy(tmp_path, "22-handwritten-ground-truth-jpg")
    (case / "source.json").unlink()
    verifier = _verifier()
    assert verifier.verify(case.parent, strict=False) == (1, [])  # local corpora need no provenance
    assert any("source.json is required" in p for p in verifier.verify(case.parent, strict=True)[1])
    expected = json.loads((case / "expected.json").read_text())
    expected["total"] = "a lot"
    (case / "expected.json").write_text(json.dumps(expected))
    assert any("total: expected a number" in p for p in verifier.verify(case.parent, strict=False)[1])
    (case / "document.jpg").write_bytes(b"not an image")
    assert any("not a PDF, JPEG" in p for p in verifier.verify(case.parent, strict=False)[1])


@pytest.mark.parametrize("case", sorted(path.name for path in BENCHMARK.iterdir() if path.is_dir()))
async def test_every_benchmark_document_is_processable(case: str) -> None:
    data = next((BENCHMARK / case).glob("document.*")).read_bytes()
    kind = sniff(data[:SNIFF_BYTES])
    assert kind is not None
    prepared = await preprocess(data, kind.mime)
    assert prepared.route == ("text" if kind.is_pdf else "image")
    assert prepared.page_count == (2 if case.startswith("04-") else 1)


def test_the_harness_scores_the_labels_themselves_perfectly() -> None:
    for case in load_cases(BENCHMARK, TEMPLATES_DIR):
        assert case.expected is not None
        result = CaseResult(case.name, status="completed")
        compare(case, copy.deepcopy(case.expected), result)
        assert result.fields_correct == result.fields_total, (case.name, result.wrong_fields)
        assert result.rows_matched == result.rows_expected == result.rows_returned


def test_eval_defaults_to_the_local_golden_set_then_the_benchmark() -> None:
    assert default_cases_dir("fake:seed") == SEED_FIXTURES_DIR
    golden = ROOT / "eval" / "golden"
    expected = golden if golden.is_dir() and any(golden.glob("*/document.*")) else BENCHMARK
    assert default_cases_dir(None) == expected
    assert default_cases_dir("openai:gpt-6-luna") == expected


@pytest.mark.requires_tesseract
async def test_the_rotated_handwritten_photo_is_turned_upright() -> None:
    data = (BENCHMARK / "23-handwritten-rotated-jpg" / "document.jpg").read_bytes()
    page = (await preprocess(data, "image/jpeg")).pages[0]
    assert page.rotation == 90
    assert (page.width, page.height) == (1240, 1754)
