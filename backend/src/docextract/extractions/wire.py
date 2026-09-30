"""Extraction data as the dashboard sees it (D-017).

The internal API sends the values of `number`, `money` and `integer` fields as decimal strings —
JavaScript numbers are doubles, so `12.50` would lose its digits and large amounts their precision —
and accepts them back the same way (JSON numbers are accepted too). Any other Decimal (a value the
definition doesn't describe) is also sent as a string. The public API keeps JSON numbers (A.1).

`search_text` builds the documents page's search column: the file name and the scalar values outside
arrays (invoice number, vendor name, total, …), lower-cased.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from docextract.templates.definition import NUMERIC_TYPES, FieldDef, ItemDef, TemplateDefinition

SEARCH_TEXT_MAX = 2000
_DECIMAL_TEXT = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")


def decimal_text(value: Decimal | int) -> str:
    """The exact digits of a number, never in exponent notation (`Decimal("1E+2")` → `"100"`)."""
    return str(value) if isinstance(value, int) else format(value, "f")


# ---- to the dashboard --------------------------------------------------------------------------------


def to_wire(definition: TemplateDefinition | None, data: Any) -> Any:
    if not isinstance(data, dict):
        return _decimals_to_text(data)
    if definition is None:
        return _decimals_to_text(data)
    return _object_to_wire(definition.fields, data)


def _object_to_wire(fields: list[FieldDef], value: dict[str, Any]) -> dict[str, Any]:
    known = {field.key: field for field in fields}
    return {
        key: _value_to_wire(known[key], item) if key in known else _decimals_to_text(item)
        for key, item in value.items()
    }


def _value_to_wire(definition: FieldDef | ItemDef, value: Any) -> Any:
    if value is None:
        return None
    if definition.type in NUMERIC_TYPES and isinstance(value, (int, Decimal)) and not isinstance(value, bool):
        return decimal_text(value)
    if definition.fields is not None and isinstance(value, dict):
        return _object_to_wire(definition.fields, value)
    items = definition.items if isinstance(definition, FieldDef) else None
    if items is not None and isinstance(value, list):
        return [_value_to_wire(items, element) for element in value]
    return _decimals_to_text(value)


def _decimals_to_text(value: Any) -> Any:
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, dict):
        return {key: _decimals_to_text(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decimals_to_text(item) for item in value]
    return value


# ---- from the dashboard ------------------------------------------------------------------------------


def from_wire(definition: TemplateDefinition, data: Any) -> Any:
    """Decimal strings of numeric fields back to numbers (blank → null); anything that doesn't parse
    is left for `conform` to report."""
    if not isinstance(data, dict):
        return data
    return _object_from_wire(definition.fields, data)


def _object_from_wire(fields: list[FieldDef], value: dict[str, Any]) -> dict[str, Any]:
    known = {field.key: field for field in fields}
    return {key: _value_from_wire(known[key], item) if key in known else item for key, item in value.items()}


def _value_from_wire(definition: FieldDef | ItemDef, value: Any) -> Any:
    if value is None:
        return None
    if definition.type in NUMERIC_TYPES and isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if not _DECIMAL_TEXT.match(text):
            return value
        try:
            number = Decimal(text)
        except InvalidOperation:  # pragma: no cover - the pattern admits only valid decimals
            return value
        if definition.type == "integer" and number == number.to_integral_value():
            return int(number)
        return number
    if definition.fields is not None and isinstance(value, dict):
        return _object_from_wire(definition.fields, value)
    items = definition.items if isinstance(definition, FieldDef) else None
    if items is not None and isinstance(value, list):
        return [_value_from_wire(items, element) for element in value]
    return value


# ---- search ------------------------------------------------------------------------------------------


def search_text(file_name: str | None, definition: TemplateDefinition | None, data: dict[str, Any] | None) -> str:
    parts = [file_name] if file_name else []
    if definition is not None and isinstance(data, dict):
        parts.extend(_scalar_values(definition.fields, data))
    return " ".join(parts).lower()[:SEARCH_TEXT_MAX]


def _scalar_values(fields: list[FieldDef], data: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for field in fields:
        value = data.get(field.key)
        if value is None or field.type == "array":
            continue
        if field.fields is not None:
            if isinstance(value, dict):
                values.extend(_scalar_values(field.fields, value))
        elif isinstance(value, bool):
            continue
        elif isinstance(value, (int, Decimal)):
            values.append(decimal_text(value))
        elif isinstance(value, str):
            values.append(value)
    return values
