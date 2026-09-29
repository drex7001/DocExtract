"""`docextract eval`: the quality gate of ARCHITECTURE.md §16.

Runs the pipeline directly — preprocessing, the extract route (optionally one `--model`), validation,
escalation, decision — on a directory of cases, without database or queue, and reports:

- **field accuracy**: leaf fields outside line items whose value equals the expected one (strings
  compared case- and whitespace-insensitively, numbers as exact decimals, `null` = `null`);
- **line-item recall / precision**: expected / returned rows matched by a returned / expected row
  with every field equal;
- **validation pass rate** (of results), **auto-completion rate** (of cases expected to succeed),
  expected failures reproduced (encrypted PDFs …);
- **cost per 1,000 pages** (pricing.yaml) and **p50 / p95 latency** per document.

A case is a directory with `document.<pdf|jpg|png|webp|heic>` and, optionally: `expected.json` (the
correct result; amounts may be JSON numbers or numeric strings), `template.json` (a full template
definition; otherwise the built-in named by `case.json` `template`, default `invoice`), `case.json`
(`template`, `failure_code` for documents that must fail) and `fake.json` (Fake provider answers).
Golden-set cases live in `eval/golden/` (never committed); synthetic seed cases in `eval/seed/`.
"""

from __future__ import annotations

import hashlib
import statistics
import time
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from docextract import jsonutil
from docextract.config import Settings
from docextract.extractions.sniff import SNIFF_BYTES, sniff
from docextract.llm.base import Purpose
from docextract.llm.config import LLMConfig, load_llm_config, single_entry
from docextract.llm.router import Budget
from docextract.llm.runtime import LLMRuntime, build_runtime
from docextract.pipeline import engine
from docextract.pipeline.preprocess import PreprocessError, preprocess
from docextract.templates.compiler import compile_schema
from docextract.templates.definition import FieldDef, TemplateDefinition, iter_fields
from docextract.templates.validation import normalize

_NUMERIC = frozenset({"number", "money", "integer"})


@dataclass
class Case:
    name: str
    document: Path
    definition: TemplateDefinition
    template_key: str
    expected: dict[str, Any] | None = None
    failure_code: str | None = None


@dataclass
class CaseResult:
    name: str
    status: str
    failure_code: str | None = None
    route: str | None = None
    pages: int = 0
    fields_correct: int = 0
    fields_total: int = 0
    rows_expected: int = 0
    rows_returned: int = 0
    rows_matched: int = 0
    validation_passed: bool | None = None
    escalated: bool = False
    provider: str | None = None
    model: str | None = None
    fallback_depth: int | None = None
    cost_usd: Decimal = Decimal(0)
    latency_ms: int = 0
    expected_failure: str | None = None
    wrong_fields: list[str] = field(default_factory=list)

    @property
    def as_expected(self) -> bool | None:
        """For cases that must fail: whether they failed with the right code."""
        if self.expected_failure is None:
            return None
        return self.status == "failed" and self.failure_code == self.expected_failure


@dataclass
class Report:
    cases: list[CaseResult]
    route: str
    model: str | None

    def _ratio(self, numerator: int, denominator: int) -> Decimal | None:
        return (Decimal(numerator) / Decimal(denominator)).quantize(Decimal("0.0001")) if denominator else None

    def summary(self) -> dict[str, Any]:
        succeeding = [case for case in self.cases if case.expected_failure is None]
        results = [case for case in succeeding if case.validation_passed is not None]
        pages = sum(case.pages for case in self.cases)
        cost = sum((case.cost_usd for case in self.cases), Decimal(0))
        latencies = sorted(case.latency_ms for case in self.cases)
        expected_failures = [case for case in self.cases if case.expected_failure is not None]
        return {
            "cases": len(self.cases),
            "field_accuracy": self._ratio(
                sum(c.fields_correct for c in succeeding), sum(c.fields_total for c in succeeding)
            ),
            "line_item_recall": self._ratio(
                sum(c.rows_matched for c in succeeding), sum(c.rows_expected for c in succeeding)
            ),
            "line_item_precision": self._ratio(
                sum(c.rows_matched for c in succeeding), sum(c.rows_returned for c in succeeding)
            ),
            "validation_pass_rate": self._ratio(sum(bool(c.validation_passed) for c in results), len(results)),
            "auto_completion_rate": self._ratio(sum(c.status == "completed" for c in succeeding), len(succeeding)),
            "expected_failures_matched": (
                f"{sum(bool(c.as_expected) for c in expected_failures)}/{len(expected_failures)}"
            ),
            "escalations": sum(c.escalated for c in self.cases),
            "pages": pages,
            "cost_usd": cost,
            "cost_per_1k_pages_usd": (cost * 1000 / pages).quantize(Decimal("0.0001")) if pages else None,
            "latency_p50_ms": int(statistics.median(latencies)) if latencies else None,
            "latency_p95_ms": _percentile(latencies, 95),
        }

    def as_json(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "model": self.model,
            "summary": self.summary(),
            "cases": [{**asdict(case), "as_expected": case.as_expected} for case in self.cases],
        }


def _percentile(values: list[int], percent: int) -> int | None:
    if not values:
        return None
    index = max(0, min(len(values) - 1, round(percent / 100 * len(values) + 0.5) - 1))
    return values[index]


# ---- loading cases -----------------------------------------------------------------------------------


def _read_json(path: Path) -> Any:
    return jsonutil.loads(path.read_bytes()) if path.is_file() else None


def load_cases(directory: Path, templates_dir: Path) -> list[Case]:
    if not directory.is_dir():
        raise FileNotFoundError(f"no evaluation cases at {directory}")
    cases = []
    for case_dir in sorted(path for path in directory.iterdir() if path.is_dir()):
        documents = sorted(case_dir.glob("document.*"))
        if not documents:
            continue
        meta = _read_json(case_dir / "case.json") or {}
        template_key = str(meta.get("template") or "invoice")
        template = _read_json(case_dir / "template.json") or _read_json(
            templates_dir / "builtin" / f"{template_key}.json"
        )
        if template is None:
            raise FileNotFoundError(f"{case_dir.name}: no template.json and no built-in template {template_key!r}")
        cases.append(
            Case(
                name=case_dir.name,
                document=documents[0],
                definition=TemplateDefinition.model_validate(template),
                template_key=template_key,
                expected=_read_json(case_dir / "expected.json"),
                failure_code=meta.get("failure_code"),
            )
        )
    return cases


# ---- comparing ---------------------------------------------------------------------------------------


def _numeric_strings_to_decimal(field: FieldDef, value: Any) -> Any:
    if value is None:
        return None
    if field.type in _NUMERIC and isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation:
            return value
    if field.fields is not None and isinstance(value, dict):
        return {sub.key: _numeric_strings_to_decimal(sub, value.get(sub.key)) for sub in field.fields}
    if field.items is not None and isinstance(value, list):
        item = field.items
        if item.fields is not None:
            return [
                {sub.key: _numeric_strings_to_decimal(sub, row.get(sub.key)) for sub in item.fields}
                if isinstance(row, dict)
                else row
                for row in value
            ]
    return value


def coerce_expected(definition: TemplateDefinition, expected: dict[str, Any]) -> dict[str, Any]:
    """Expected data as the pipeline would produce it: numeric strings → decimals, then normalized."""
    coerced = {f.key: _numeric_strings_to_decimal(f, expected.get(f.key)) for f in definition.fields}
    return normalize(definition, coerced)


def _same(expected: Any, actual: Any) -> bool:
    if isinstance(expected, str) and isinstance(actual, str):
        return " ".join(expected.split()).casefold() == " ".join(actual.split()).casefold()
    if isinstance(expected, (int, Decimal)) and isinstance(actual, (int, Decimal)):
        if isinstance(expected, bool) or isinstance(actual, bool):
            return expected is actual
        return Decimal(expected) == Decimal(actual)
    return bool(expected == actual)


def _value(data: dict[str, Any] | None, path: str) -> Any:
    current: Any = data
    for part in path.split("."):
        current = current.get(part) if isinstance(current, dict) else None
    return current


def _rows_match(item_fields: list[FieldDef], expected: Any, actual: Any) -> bool:
    if not isinstance(expected, dict) or not isinstance(actual, dict):
        return False
    return all(_same(expected.get(f.key), actual.get(f.key)) for f in item_fields)


def compare(case: Case, data: dict[str, Any] | None, result: CaseResult) -> None:
    if case.expected is None:
        return
    expected = coerce_expected(case.definition, case.expected)
    for entry in iter_fields(case.definition.fields):
        if "[]" in entry.path or not isinstance(entry.field, FieldDef):
            continue
        if entry.field.fields is not None:
            continue  # objects are scored through their leaves
        if entry.field.items is not None:
            item_fields = entry.field.items.fields
            expected_rows = _value(expected, entry.path) or []
            actual_rows = (_value(data, entry.path) or []) if data else []
            if item_fields is None:  # an array of scalars scores as one field
                result.fields_total += 1
                if _same(expected_rows, actual_rows):
                    result.fields_correct += 1
                continue
            remaining = list(actual_rows)
            matched = 0
            for row in expected_rows:
                hit = next(
                    (i for i, candidate in enumerate(remaining) if _rows_match(item_fields, row, candidate)), None
                )
                if hit is not None:
                    remaining.pop(hit)
                    matched += 1
            result.rows_expected += len(expected_rows)
            result.rows_returned += len(actual_rows)
            result.rows_matched += matched
            continue
        result.fields_total += 1
        if data is not None and _same(_value(expected, entry.path), _value(data, entry.path)):
            result.fields_correct += 1
        else:
            result.wrong_fields.append(entry.path)


# ---- running -----------------------------------------------------------------------------------------


def eval_config(settings: Settings, *, purpose: Purpose, model: str | None) -> LLMConfig:
    config = load_llm_config(settings)
    return single_entry(config, purpose, model) if model else config


async def run_case(case: Case, runtime: LLMRuntime, options: engine.ProcessingOptions) -> CaseResult:
    started = time.monotonic()
    result = CaseResult(case.name, status="failed", expected_failure=case.failure_code)
    data = case.document.read_bytes()
    kind = sniff(data[:SNIFF_BYTES])
    budget = Budget(runtime.config.policy.per_document_cost_cap_usd)
    try:
        if kind is None:
            raise PreprocessError("image_unreadable", "not a supported document type")
        prepared = await preprocess(data, kind.mime)
    except PreprocessError as exc:
        result.failure_code = exc.code
        result.latency_ms = int((time.monotonic() - started) * 1000)
        compare(case, None, result)
        return result
    template = engine.TemplateInput(case.template_key, case.definition, compile_schema(case.definition))
    outcome = await engine.extract(
        runtime.router, prepared, template, options, budget, document_sha256=hashlib.sha256(data).hexdigest()
    )
    result.route = prepared.route
    result.pages = prepared.page_count
    result.status = outcome.status
    result.failure_code = outcome.failure_code or ("provider_unavailable" if outcome.status == "unavailable" else None)
    result.validation_passed = outcome.report.passed if outcome.report else None
    result.escalated = outcome.escalated
    result.provider, result.model, result.fallback_depth = outcome.provider, outcome.model, outcome.fallback_depth
    result.cost_usd = sum((call.cost_usd for call in outcome.calls), Decimal(0))
    result.latency_ms = int((time.monotonic() - started) * 1000)
    compare(case, outcome.data, result)
    return result


async def run_eval(
    settings: Settings,
    cases_dir: Path,
    *,
    purpose: Purpose = "extract",
    model: str | None = None,
    escalation: bool = True,
    limit: int | None = None,
) -> Report:
    cases = load_cases(cases_dir, settings.templates_dir)[:limit]
    config = eval_config(settings, purpose=purpose, model=model)
    runtime = build_runtime(config, canned_dir=cases_dir)
    options = engine.ProcessingOptions(review_mode="auto", escalation=escalation)
    try:
        results = [await run_case(case, runtime, options) for case in cases]
    finally:
        await runtime.aclose()
    return Report(results, purpose, model)


def render(report: Report) -> str:
    lines = [f"Route: {report.route}{f'  model: {report.model}' if report.model else ''}", ""]
    header = (
        f"{'case':<28} {'route':<6} {'status':<18} {'fields':>7} {'rows':>7} {'valid':>5} {'esc':>3} "
        f"{'cost $':>9} {'ms':>6}"
    )
    lines += [header, "-" * len(header)]
    for case in report.cases:
        status = case.status if case.status != "failed" else f"failed:{case.failure_code}"
        if case.as_expected is not None:
            status = ("ok " if case.as_expected else "BAD ") + (case.failure_code or "-")
        fields = f"{case.fields_correct}/{case.fields_total}" if case.fields_total else "-"
        rows = f"{case.rows_matched}/{case.rows_expected}" if case.rows_expected else "-"
        valid = {True: "yes", False: "no", None: "-"}[case.validation_passed]
        lines.append(
            f"{case.name[:28]:<28} {case.route or '-':<6} {status[:18]:<18} {fields:>7} {rows:>7} {valid:>5} "
            f"{'y' if case.escalated else '':>3} {case.cost_usd:>9} {case.latency_ms:>6}"
        )
    summary = report.summary()
    per_1k = summary["cost_per_1k_pages_usd"]

    def pct(value: Decimal | None) -> str:
        return f"{value * 100:.1f} %" if value is not None else "n/a"

    lines += [
        "",
        f"Field accuracy          {pct(summary['field_accuracy'])}",
        f"Line items              recall {pct(summary['line_item_recall'])}, "
        f"precision {pct(summary['line_item_precision'])}",
        f"Validation pass rate    {pct(summary['validation_pass_rate'])}",
        f"Auto-completion rate    {pct(summary['auto_completion_rate'])}",
        f"Expected failures       {summary['expected_failures_matched']}",
        f"Escalations             {summary['escalations']}",
        f"Cost                    {summary['cost_usd']} USD for {summary['pages']} pages "
        f"({per_1k if per_1k is not None else 'n/a'} USD / 1k pages)",
        f"Latency                 p50 {summary['latency_p50_ms']} ms, p95 {summary['latency_p95_ms']} ms",
    ]
    return "\n".join(lines)
