"""Rules engine (ARCHITECTURE.md §11, Appendix B.4): every vector in `templates/rule_tests.json`, plus
structural conformance, normalization and the review policy."""

from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from docextract import jsonutil
from docextract.templates import patterns
from docextract.templates.definition import TemplateDefinition
from docextract.templates.validation import conform, normalize, review_reasons, validate

VECTORS_FILE = Path(__file__).resolve().parents[2] / "templates" / "rule_tests.json"
VECTORS: dict[str, Any] = jsonutil.loads(VECTORS_FILE.read_bytes())


def _definition(rules: list[dict[str, Any]] | None = None) -> TemplateDefinition:
    return TemplateDefinition.model_validate(
        {"name": "Vectors", "document_type": "vectors", "fields": VECTORS["fields"], "rules": rules or []}
    )


@pytest.mark.parametrize("case", VECTORS["cases"], ids=[case["name"] for case in VECTORS["cases"]])
def test_rule_vector(case: dict[str, Any]) -> None:
    definition = _definition([case["rule"]])
    assert conform(definition, case["data"]) == []
    report = validate(definition, normalize(definition, case["data"]))
    [check] = [check for check in report.checks if check.rule == case["rule"]["id"]]
    produced = check.as_json()
    for key, expected in case["expect"].items():
        if key == "skipped" and expected is False:
            assert "skipped" not in produced
        else:
            assert produced.get(key) == expected, f"{key}: {produced}"


@pytest.mark.parametrize("case", VECTORS["format_cases"], ids=[case["name"] for case in VECTORS["format_cases"]])
def test_format_vector(case: dict[str, Any]) -> None:
    definition = _definition()
    report = validate(definition, normalize(definition, case["data"]))
    failures = [check.field for check in report.checks if check.rule == "format" and not check.passed]
    assert failures == case["expect_failures"]


@pytest.mark.parametrize(
    "case", VECTORS["missing_required_cases"], ids=[case["name"] for case in VECTORS["missing_required_cases"]]
)
def test_missing_required_vector(case: dict[str, Any]) -> None:
    definition = _definition()
    report = validate(definition, normalize(definition, case["data"]))
    assert report.missing_required == case["expect_missing"]
    assert report.passed is (not case["expect_missing"])


def test_every_rule_type_has_vectors() -> None:
    covered = {case["rule"]["type"] for case in VECTORS["cases"]}
    assert covered == {
        "sum_equals",
        "add_equals",
        "multiply_equals",
        "date_order",
        "regex",
        "range",
        "required_if",
        "one_of_present",
        "iso_currency",
    }


def test_conform_reports_structural_problems() -> None:
    definition = _definition()
    data = jsonutil.loads(
        """{"doc_number": 12, "unknown": 1, "count": 1.5, "verified": "yes", "total": "12.00",
            "vendor": {"name": "Acme", "extra": true}, "lines": [null, {"amount": "x"}], "tags": [1]}"""
    )
    assert conform(definition, data) == [
        "unknown: unknown field",
        "doc_number: expected a string",
        "count: expected an integer",
        "verified: expected true or false",
        "vendor.extra: unknown field",
        "lines[0]: must not be null",
        "lines[1].amount: expected a number",
        "tags[0]: expected a string",
        "total: expected a number",
    ]
    assert conform(definition, [1, 2]) == ["$: expected a JSON object"]
    assert conform(definition, {"count": Decimal("2.0"), "total": True}) == ["total: expected a number"]


def test_normalize_fills_trims_and_canonicalizes() -> None:
    definition = _definition()
    data = jsonutil.loads(
        """{"doc_number": "  INV-1  ", "currency": " eur", "cost_center": "sales", "count": 3.0,
            "vendor": {"name": " Acme "}, "lines": [{"description": "\\t", "amount": 1.50}], "reference": ""}"""
    )
    normalized = normalize(definition, data)
    assert list(normalized) == [field["key"] for field in VECTORS["fields"]]  # every key, definition order
    assert normalized["doc_number"] == "INV-1"
    assert normalized["currency"] == "EUR"
    assert normalized["cost_center"] == "SALES"
    assert normalized["count"] == 3
    assert isinstance(normalized["count"], int)
    assert normalized["reference"] is None
    assert normalized["vendor"] == {"name": "Acme", "tax_id": None, "country": None}
    assert normalized["lines"] == [
        {"description": None, "quantity": None, "unit_price": None, "amount": Decimal("1.50")}
    ]
    assert normalized["tags"] is None
    assert data["doc_number"] == "  INV-1  "  # the input is not modified


def test_money_stays_exact_through_validation() -> None:
    definition = _definition(
        [
            {
                "id": "sum",
                "type": "sum_equals",
                "array": "lines",
                "item_field": "amount",
                "target": "subtotal",
                "tolerance": 0,
            }
        ]
    )
    data = jsonutil.loads('{"lines": [{"amount": 0.10}, {"amount": 0.20}], "subtotal": 0.30}')
    report = validate(definition, normalize(definition, data))
    assert report.checks[0].passed
    assert jsonutil.dumps(normalize(definition, data)["subtotal"]) == b"0.30"


def test_review_reasons_follow_the_policy() -> None:
    fields = VECTORS["fields"]
    rules = [
        {"id": "err", "type": "range", "field": "total", "min": 0},
        {"id": "warn", "type": "range", "field": "count", "max": 1, "severity": "warning"},
    ]
    data = {"total": -1, "count": 5, "vendor": {"name": None}, "lines": [{"description": "a", "amount": 1}]}
    default = TemplateDefinition.model_validate({"name": "t", "document_type": "t", "fields": fields, "rules": rules})
    report = validate(default, normalize(default, data))
    assert [check.rule for check in report.errors] == ["err"]
    assert [check.rule for check in report.warnings] == ["warn"]
    assert report.missing_required == ["vendor.name"]
    assert review_reasons(default, report) == ["validation_failed", "missing_required"]

    lenient = default.model_copy(
        update={"review_policy": default.review_policy.model_copy(update={"require_review_on": []})}
    )
    assert review_reasons(lenient, report) == []

    only_warnings = validate(default, normalize(default, {**data, "total": 1, "vendor": {"name": "A"}}))
    assert review_reasons(default, only_warnings) == []
    strict = default.model_copy(
        update={"review_policy": default.review_policy.model_copy(update={"require_review_on": ["validation_warning"]})}
    )
    assert review_reasons(strict, only_warnings) == ["validation_failed"]


def test_report_json_shape() -> None:
    definition = _definition([{"id": "r", "type": "range", "field": "total", "min": 0}])
    report = validate(
        definition,
        normalize(definition, {"total": -5, "vendor": {"name": "A"}, "lines": [{"description": "a", "amount": 1}]}),
    )
    assert report.as_json() == {
        "passed": False,
        "checks": [
            {
                "rule": "r",
                "passed": False,
                "severity": "error",
                "field": "total",
                "detail": "total is -5, below the minimum 0",
            }
        ],
        "missing_required": [],
    }


def test_regex_rules_run_in_linear_time() -> None:
    """RE2 (D-035): a pattern that backtracks catastrophically in Python's `re` returns at once."""
    definition = TemplateDefinition.model_validate(
        {
            "name": "ReDoS",
            "document_type": "redos",
            "fields": [{"key": "ref", "type": "string"}],
            "rules": [{"id": "nested", "type": "regex", "field": "ref", "pattern": "^(a+)+$"}],
        }
    )
    started = time.perf_counter()
    report = validate(definition, normalize(definition, {"ref": "a" * 999 + "!"}))
    assert time.perf_counter() - started < 0.5
    assert [(check.rule, check.passed) for check in report.checks] == [("nested", False)]
    assert validate(definition, normalize(definition, {"ref": "a" * 999})).passed


def test_regex_patterns_use_re2_syntax() -> None:
    assert patterns.search(r"^\p{Lu}{2}\d{2}$", "ÄB12")  # Unicode classes work
    assert not patterns.search(r"^\d+$", "١٢٣")  # \d is ASCII in RE2 (Python's re would match Arabic digits)
    assert patterns.search("(?i)^inv", "INV-1")
    with pytest.raises(patterns.PatternError, match="invalid perl operator"):
        patterns.compile_pattern("(?<=a)b")
