"""The rules engine (ARCHITECTURE.md §11, Appendix B.4, C.1 steps 8-9) — implemented once, here.

Three steps over data parsed with `jsonutil.loads` (numbers are `Decimal`, never float):

1. `conform` — structural check against the definition (unknown keys, wrong JSON types). Strict
   provider schemas guarantee it; JSON-mode providers and human corrections might not.
2. `normalize` — every key present, strings trimmed (blank → null), currencies upper-cased, enum
   values mapped to their canonical spelling, integral numbers of `integer` fields as ints.
3. `validate` — format checks (dates, currencies, enums), `missing_required`, then every rule.
   Arithmetic is exact `Decimal` with the rule's tolerance. A rule whose inputs are null is
   reported as skipped (passed, `skipped: true`) — missing values are `missing_required`'s job.

The dashboard validates edits through `/api/internal/validate` (M6) rather than a second
implementation; `templates/rule_tests.json` holds the shared test vectors.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from docextract.templates import patterns
from docextract.templates.definition import (
    AddEqualsRule,
    DateOrderRule,
    FieldDef,
    IsoCurrencyRule,
    ItemDef,
    MultiplyEqualsRule,
    OneOfPresentRule,
    RangeRule,
    RegexRule,
    RequiredIfRule,
    Rule,
    SumEqualsRule,
    TemplateDefinition,
)
from docextract.templates.iso4217 import CURRENCY_CODES

Severity = Literal["error", "warning"]

MAX_ARRAY_ITEMS = 2000
MAX_STRING_LENGTH = 20_000
MAX_REGEX_INPUT = 1000
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TEXT_TYPES = frozenset({"string", "date", "datetime", "currency", "enum"})


@dataclass(frozen=True)
class Check:
    rule: str
    passed: bool
    severity: Severity = "error"
    field: str | None = None
    detail: str | None = None
    skipped: bool = False

    def as_json(self) -> dict[str, Any]:
        body: dict[str, Any] = {"rule": self.rule, "passed": self.passed}
        if not self.passed:
            body["severity"] = self.severity
        if self.field is not None:
            body["field"] = self.field
        if self.detail is not None:
            body["detail"] = self.detail
        if self.skipped:
            body["skipped"] = True
        return body


@dataclass(frozen=True)
class ValidationReport:
    checks: list[Check] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)

    @property
    def errors(self) -> list[Check]:
        return [check for check in self.checks if not check.passed and check.severity == "error"]

    @property
    def warnings(self) -> list[Check]:
        return [check for check in self.checks if not check.passed and check.severity == "warning"]

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks) and not self.missing_required

    def as_json(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checks": [check.as_json() for check in self.checks],
            "missing_required": list(self.missing_required),
        }


def review_reasons(definition: TemplateDefinition, report: ValidationReport) -> list[str]:
    """Why a result needs human review under the template's review policy (C.1 step 11)."""
    triggers = set(definition.review_policy.require_review_on)
    reasons = []
    if ("validation_error" in triggers and report.errors) or ("validation_warning" in triggers and report.warnings):
        reasons.append("validation_failed")
    if "missing_required" in triggers and report.missing_required:
        reasons.append("missing_required")
    return reasons


# ---- 1. conform ------------------------------------------------------------------------------------


def conform(definition: TemplateDefinition, data: Any) -> list[str]:
    """Structural problems, as `path: message` strings (empty when the data fits the template)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["$: expected a JSON object"]
    _conform_object(definition.fields, data, "", errors)
    return errors[:50]


def _conform_object(fields: list[FieldDef], value: dict[str, Any], prefix: str, errors: list[str]) -> None:
    known = {definition.key: definition for definition in fields}
    errors.extend(f"{prefix}{key}: unknown field" for key in value if key not in known)
    for definition in fields:
        if definition.key in value:
            _conform_value(definition, value[definition.key], f"{prefix}{definition.key}", errors, nullable=True)


def _conform_value(definition: FieldDef | ItemDef, value: Any, path: str, errors: list[str], *, nullable: bool) -> None:
    if value is None:
        if not nullable:
            errors.append(f"{path}: must not be null")
        return
    kind = definition.type
    if kind in _TEXT_TYPES:
        if not isinstance(value, str):
            errors.append(f"{path}: expected a string")
        elif len(value) > MAX_STRING_LENGTH:
            errors.append(f"{path}: longer than {MAX_STRING_LENGTH} characters")
    elif kind in ("number", "money"):
        if _number(value) is None:
            errors.append(f"{path}: expected a number")
    elif kind == "integer":
        number = _number(value)
        if number is None or number != number.to_integral_value():
            errors.append(f"{path}: expected an integer")
    elif kind == "boolean":
        if not isinstance(value, bool):
            errors.append(f"{path}: expected true or false")
    elif kind == "object":
        if not isinstance(value, dict):
            errors.append(f"{path}: expected an object")
        else:
            assert definition.fields is not None
            _conform_object(definition.fields, value, f"{path}.", errors)
    elif kind == "array":
        if not isinstance(value, list):
            errors.append(f"{path}: expected an array")
        elif len(value) > MAX_ARRAY_ITEMS:
            errors.append(f"{path}: more than {MAX_ARRAY_ITEMS} items")
        else:
            assert isinstance(definition, FieldDef)
            assert definition.items is not None
            for index, item in enumerate(value):
                _conform_value(definition.items, item, f"{path}[{index}]", errors, nullable=False)


# ---- 2. normalize ----------------------------------------------------------------------------------


def normalize(definition: TemplateDefinition, data: dict[str, Any]) -> dict[str, Any]:
    """Canonical form of conforming data (see module docstring). Returns a new dict."""
    return _normalize_object(definition.fields, data)


def _normalize_object(fields: list[FieldDef], value: dict[str, Any]) -> dict[str, Any]:
    return {definition.key: _normalize_value(definition, value.get(definition.key)) for definition in fields}


def _normalize_value(definition: FieldDef | ItemDef, value: Any) -> Any:
    if value is None:
        return None
    kind = definition.type
    if kind in _TEXT_TYPES and isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if kind == "currency":
            return text.upper()
        if kind == "enum" and definition.values is not None and text not in definition.values:
            canonical = {candidate.casefold(): candidate for candidate in definition.values}
            return canonical.get(text.casefold(), text)
        return text
    if kind == "integer" and isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    if kind == "object" and isinstance(value, dict) and definition.fields is not None:
        return _normalize_object(definition.fields, value)
    if kind == "array" and isinstance(value, list) and isinstance(definition, FieldDef) and definition.items:
        item = definition.items
        return [_normalize_value(item, element) if element is not None else None for element in value]
    return value


# ---- 3. validate -----------------------------------------------------------------------------------


def validate(definition: TemplateDefinition, data: dict[str, Any]) -> ValidationReport:
    """Format checks, missing required fields and every rule, over normalized data."""
    checks = list(_format_checks(definition.fields, data, ""))
    missing = list(_missing_required(definition.fields, data, ""))
    checks.extend(evaluate_rule(rule, data) for rule in definition.rules)
    return ValidationReport(checks=checks, missing_required=missing)


def _number(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, Decimal) and value.is_finite():
        return value
    return None


def _fmt(value: Decimal) -> str:
    return format(value, "f")


def parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not _DATE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _format_problem(definition: FieldDef | ItemDef, value: Any) -> str | None:
    kind = definition.type
    if kind == "date" and parse_date(value) is None:
        return "not a valid ISO 8601 date (YYYY-MM-DD)"
    if kind == "datetime" and parse_datetime(value) is None:
        return "not a valid ISO 8601 date and time"
    if kind == "currency" and value not in CURRENCY_CODES:
        return "not an ISO 4217 currency code"
    if kind == "enum" and definition.values is not None and value not in definition.values:
        return f"not one of the allowed values ({', '.join(definition.values[:10])})"
    return None


def _format_checks(fields: list[FieldDef], data: dict[str, Any], prefix: str) -> Iterator[Check]:
    for definition in fields:
        value = data.get(definition.key)
        path = f"{prefix}{definition.key}"
        if value is None:
            continue
        if definition.fields is not None and isinstance(value, dict):
            yield from _format_checks(definition.fields, value, f"{path}.")
        elif definition.items is not None and isinstance(value, list):
            item = definition.items
            for index, element in enumerate(value):
                if item.fields is not None and isinstance(element, dict):
                    yield from _format_checks(item.fields, element, f"{path}[{index}].")
                elif element is not None and (problem := _format_problem(item, element)):
                    yield Check("format", False, field=f"{path}[{index}]", detail=problem)
        elif problem := _format_problem(definition, value):
            yield Check("format", False, field=path, detail=problem)


def _missing_required(fields: list[FieldDef], data: dict[str, Any], prefix: str) -> Iterator[str]:
    for definition in fields:
        value = data.get(definition.key)
        path = f"{prefix}{definition.key}"
        if value is None or (definition.type == "array" and value == []):
            if definition.required:
                yield path
            continue
        if definition.fields is not None and isinstance(value, dict):
            yield from _missing_required(definition.fields, value, f"{path}.")
        elif definition.items is not None and definition.items.fields is not None and isinstance(value, list):
            for index, element in enumerate(value):
                if isinstance(element, dict):
                    yield from _missing_required(definition.items.fields, element, f"{path}[{index}].")


def value_at(data: dict[str, Any], path: str) -> Any:
    """The value at a dotted path through objects; None when any step is missing or null."""
    current: Any = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def evaluate_rule(rule: Rule, data: dict[str, Any]) -> Check:
    match rule:
        case SumEqualsRule():
            return _sum_equals(rule, data)
        case AddEqualsRule():
            return _add_equals(rule, data)
        case MultiplyEqualsRule():
            return _multiply_equals(rule, data)
        case DateOrderRule():
            return _date_order(rule, data)
        case RegexRule():
            return _regex(rule, data)
        case RangeRule():
            return _range(rule, data)
        case RequiredIfRule():
            return _required_if(rule, data)
        case OneOfPresentRule():
            return _one_of_present(rule, data)
        case IsoCurrencyRule():
            return _iso_currency(rule, data)


def _passed(rule: Rule) -> Check:
    return Check(rule.id, True)


def _skipped(rule: Rule, detail: str) -> Check:
    return Check(rule.id, True, detail=f"not evaluated: {detail}", skipped=True)


def _failed(rule: Rule, field_path: str | None, detail: str) -> Check:
    return Check(rule.id, False, severity=rule.severity, field=field_path, detail=detail)


def _sum_equals(rule: SumEqualsRule, data: dict[str, Any]) -> Check:
    target = _number(value_at(data, rule.target))
    items = value_at(data, rule.array)
    if target is None:
        return _skipped(rule, f"{rule.target} is null")
    if not isinstance(items, list):
        return _skipped(rule, f"{rule.array} is null")
    total = Decimal(0)
    for index, item in enumerate(items):
        amount = _number(item.get(rule.item_field)) if isinstance(item, dict) else None
        if amount is None:
            return _skipped(rule, f"{rule.array}[{index}].{rule.item_field} is null")
        total += amount
    if abs(total - target) <= rule.tolerance:
        return _passed(rule)
    return _failed(
        rule,
        rule.target,
        f"{rule.array} {rule.item_field} values sum to {_fmt(total)} but {rule.target} is {_fmt(target)}",
    )


def _add_equals(rule: AddEqualsRule, data: dict[str, Any]) -> Check:
    target = _number(value_at(data, rule.target))
    if target is None:
        return _skipped(rule, f"{rule.target} is null")
    values = [(operand, _number(value_at(data, operand.removeprefix("-")))) for operand in rule.operands]
    if all(value is None for _, value in values):
        return _skipped(rule, "every operand is null")
    total = Decimal(0)
    for operand, value in values:  # a null operand (no discount, no tax) counts as 0
        total += -(value or 0) if operand.startswith("-") else (value or 0)
    if abs(total - target) <= rule.tolerance:
        return _passed(rule)
    expression = " ".join(
        (f"- {operand[1:]}" if operand.startswith("-") else f"+ {operand}") for operand in rule.operands
    ).removeprefix("+ ")
    return _failed(rule, rule.target, f"{expression} = {_fmt(total)} but {rule.target} is {_fmt(target)}")


def _product_problem(rule: MultiplyEqualsRule, row: dict[str, Any], label: str) -> str | None:
    """None when the row passes or can't be evaluated; else a description of the mismatch."""
    factors = [_number(row.get(key)) for key in rule.factors]
    target = _number(row.get(rule.target))
    if target is None or any(factor is None for factor in factors):
        return None
    product = Decimal(1)
    for factor in factors:
        assert factor is not None
        product *= factor
    if abs(product - target) <= rule.tolerance:
        return None
    return f"{label}{' * '.join(rule.factors)} = {_fmt(product)} but {rule.target} is {_fmt(target)}"


def _evaluable(rule: MultiplyEqualsRule, row: Any) -> bool:
    return isinstance(row, dict) and all(_number(row.get(key)) is not None for key in [*rule.factors, rule.target])


def _multiply_equals(rule: MultiplyEqualsRule, data: dict[str, Any]) -> Check:
    if rule.array is None:
        if not _evaluable(rule, data):
            return _skipped(rule, "a factor or the target is null")
        problem = _product_problem(rule, data, "")
        return _failed(rule, rule.target, problem) if problem else _passed(rule)
    rows = value_at(data, rule.array)
    if not isinstance(rows, list) or not any(_evaluable(rule, row) for row in rows):
        return _skipped(rule, f"no {rule.array} item has every value")
    failures = [
        (index, problem)
        for index, row in enumerate(rows)
        if isinstance(row, dict) and (problem := _product_problem(rule, row, f"{rule.array}[{index}]: "))
    ]
    if not failures:
        return _passed(rule)
    detail = "; ".join(problem for _, problem in failures[:3])
    if len(failures) > 3:
        detail += f"; and {len(failures) - 3} more"
    return _failed(rule, f"{rule.array}[{failures[0][0]}].{rule.target}", detail)


def _as_date(value: Any) -> date | None:
    parsed = parse_datetime(value)
    return parsed.date() if parsed is not None else parse_date(value)


def _date_order(rule: DateOrderRule, data: dict[str, Any]) -> Check:
    earlier, later = _as_date(value_at(data, rule.earlier)), _as_date(value_at(data, rule.later))
    if earlier is None or later is None:
        return _skipped(rule, f"{rule.earlier if earlier is None else rule.later} is null or not a date")
    if later > earlier or (rule.allow_equal and later == earlier):
        return _passed(rule)
    relation = "before" if later < earlier else "the same day as"
    return _failed(rule, rule.later, f"{rule.later} ({later}) is {relation} {rule.earlier} ({earlier})")


def _regex(rule: RegexRule, data: dict[str, Any]) -> Check:
    value = value_at(data, rule.field)
    if value is None:
        return _skipped(rule, f"{rule.field} is null")
    if not isinstance(value, str) or len(value) > MAX_REGEX_INPUT:
        return _failed(rule, rule.field, "value cannot be checked against the pattern")
    if patterns.search(rule.pattern, value):
        return _passed(rule)
    return _failed(rule, rule.field, "does not match pattern")


def _range(rule: RangeRule, data: dict[str, Any]) -> Check:
    value = _number(value_at(data, rule.field))
    if value is None:
        return _skipped(rule, f"{rule.field} is null")
    if rule.min is not None and value < rule.min:
        return _failed(rule, rule.field, f"{rule.field} is {_fmt(value)}, below the minimum {_fmt(rule.min)}")
    if rule.max is not None and value > rule.max:
        return _failed(rule, rule.field, f"{rule.field} is {_fmt(value)}, above the maximum {_fmt(rule.max)}")
    return _passed(rule)


def _same(value: Any, expected: str | Decimal | bool) -> bool:
    if isinstance(expected, bool) or isinstance(value, bool):
        return value is expected
    number = _number(value)
    if isinstance(expected, Decimal) or number is not None:
        # A numeric field compares as a number even when `if_equals` was written as a string ("2"), which
        # is how decimals travel through the builder (D-017).
        try:
            wanted = expected if isinstance(expected, Decimal) else Decimal(expected)
        except ArithmeticError:
            return False
        return number is not None and wanted.is_finite() and number == wanted
    return isinstance(value, str) and value == expected


def _required_if(rule: RequiredIfRule, data: dict[str, Any]) -> Check:
    condition = value_at(data, rule.if_field)
    applies = condition is not None and (rule.if_equals is None or _same(condition, rule.if_equals))
    if applies and value_at(data, rule.field) is None:
        return _failed(rule, rule.field, f"{rule.field} is required when {rule.if_field} is present")
    return _passed(rule)


def _one_of_present(rule: OneOfPresentRule, data: dict[str, Any]) -> Check:
    if any(value_at(data, path) is not None for path in rule.fields):
        return _passed(rule)
    return _failed(rule, rule.fields[0], f"one of {', '.join(rule.fields)} is required")


def _iso_currency(rule: IsoCurrencyRule, data: dict[str, Any]) -> Check:
    value = value_at(data, rule.field)
    if value is None:
        return _skipped(rule, f"{rule.field} is null")
    if isinstance(value, str) and value.upper() in CURRENCY_CODES:
        return _passed(rule)
    return _failed(rule, rule.field, "not an ISO 4217 currency code")
