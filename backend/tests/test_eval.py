"""`docextract eval` (§16): metrics on the seed fixtures with the Fake provider, scoring rules, the CLI."""

from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path

from docextract.config import SEED_FIXTURES_DIR, TEMPLATES_DIR
from docextract.evaluation import CaseResult, compare, load_cases, run_eval

from .conftest import make_settings, run_cli


async def test_seed_fixtures_score_perfectly_with_canned_answers() -> None:
    report = await run_eval(make_settings(), SEED_FIXTURES_DIR, model="fake:seed")
    summary = report.summary()
    assert summary["cases"] == 11
    assert summary["field_accuracy"] == Decimal("1.0000")
    assert summary["line_item_recall"] == Decimal("1.0000")
    assert summary["line_item_precision"] == Decimal("1.0000")
    assert summary["validation_pass_rate"] == Decimal("1.0000")
    assert summary["auto_completion_rate"] == Decimal("1.0000")
    assert summary["expected_failures_matched"] == "1/1"
    assert summary["escalations"] == 1  # the injected-instructions case
    assert summary["cost_usd"] == Decimal(0)
    assert summary["latency_p50_ms"] is not None
    by_name = {case.name: case for case in report.cases}
    assert by_name["injected-instructions"].escalated
    assert by_name["encrypted-pdf"].as_expected is True
    assert by_name["scan-no-text-layer"].route == "image"
    # One case per built-in template (M7).
    for name in ("credit-note-template", "receipt", "purchase-order"):
        assert (by_name[name].status, by_name[name].wrong_fields) == ("completed", []), name


async def test_without_escalation_the_injected_case_is_caught_but_not_fixed() -> None:
    report = await run_eval(make_settings(), SEED_FIXTURES_DIR, model="fake:seed", escalation=False)
    injected = next(case for case in report.cases if case.name == "injected-instructions")
    assert injected.status == "needs_review"
    assert injected.validation_passed is False
    assert injected.wrong_fields == ["total"]
    summary = report.summary()
    assert summary["auto_completion_rate"] < 1
    assert summary["field_accuracy"] < 1


def test_expected_amounts_may_be_numeric_strings_and_rows_match_in_any_order(tmp_path: Path) -> None:
    case_dir = tmp_path / "strings"
    shutil.copytree(SEED_FIXTURES_DIR / "born-digital", case_dir)
    expected = json.loads((case_dir / "expected.json").read_text())
    expected["total"] = "165.20"
    for row in expected["line_items"]:
        row["amount"] = str(row["amount"])
    (case_dir / "expected.json").write_text(json.dumps(expected))
    (case) = load_cases(tmp_path, TEMPLATES_DIR)[0]
    actual = json.loads((SEED_FIXTURES_DIR / "born-digital" / "expected.json").read_text(), parse_float=Decimal)
    actual["line_items"].reverse()
    actual["vendor"]["name"] = "  ACME   supplies ltd "  # case and whitespace don't count
    result = CaseResult("strings", status="completed")
    compare(case, actual, result)
    assert (result.fields_correct, result.fields_total) == (14, 14)
    assert (result.rows_matched, result.rows_expected, result.rows_returned) == (2, 2, 2)
    actual["line_items"][0]["amount"] = Decimal("15.01")
    actual["due_date"] = None
    result = CaseResult("strings", status="completed")
    compare(case, actual, result)
    assert result.rows_matched == 1
    assert result.wrong_fields == ["due_date"]


def test_the_cli_prints_metrics_and_gates_on_field_accuracy() -> None:
    completed = run_cli("eval", "--model", "fake:seed")
    assert completed.returncode == 0, completed.stderr
    assert "Field accuracy          100.0 %" in completed.stdout
    assert "Expected failures       1/1" in completed.stdout
    as_json = run_cli("eval", "--model", "fake:seed", "--json", "--no-escalation", "--limit", "3")
    assert as_json.returncode == 0, as_json.stderr
    body = json.loads(as_json.stdout)
    assert body["summary"]["cases"] == 3
    gated = run_cli("eval", "--model", "fake:seed", "--no-escalation", "--fail-under", "0.999")
    assert gated.returncode == 1
    assert "below 0.999" in gated.stderr
    unknown = run_cli("eval", "--model", "openai:gpt-6-luna")  # no key in the environment
    assert unknown.returncode == 2
    assert "not configured" in unknown.stderr
