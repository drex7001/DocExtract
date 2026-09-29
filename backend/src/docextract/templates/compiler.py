"""Template compiler: definition → **portable schema** (ARCHITECTURE.md §10.2, Appendix B.3).

The portable schema is the subset of JSON Schema every supported provider accepts: `object` (all
properties required, `additionalProperties: false`), `array`, `string`, `number`, `integer`,
`boolean`, `enum`, nullability via `["<type>", "null"]`, and `description`. Nothing else — patterns,
ranges, formats and currencies are enforced by the rules engine, not the schema. Provider dialects
are derived from it by `llm/schema_translate.py` (M4).

Every field is nullable, required ones included (D-026): a value that isn't on the document must
come back as null and be flagged `missing_required` by validation, never invented to satisfy the
schema. Array elements themselves are not nullable.
"""

from __future__ import annotations

from typing import Any

from docextract.templates.definition import FieldDef, ItemDef, TemplateDefinition

PORTABLE_KEYWORDS = frozenset(
    {"type", "properties", "required", "additionalProperties", "items", "enum", "description"}
)
PORTABLE_TYPES = frozenset({"object", "array", "string", "number", "integer", "boolean", "null"})

_JSON_TYPE = {
    "string": "string",
    "number": "number",
    "integer": "integer",
    "money": "number",
    "date": "string",
    "datetime": "string",
    "currency": "string",
    "boolean": "boolean",
    "enum": "string",
    "object": "object",
    "array": "array",
}
# Format hints the schema cannot express; they go into the description the model reads.
_TYPE_HINT = {
    "money": "Amount as a plain number, without currency symbol or thousands separators.",
    "date": "ISO 8601 date YYYY-MM-DD.",
    "datetime": "ISO 8601 date and time, e.g. 2026-09-28T14:30:00Z.",
    "currency": "ISO 4217 currency code, e.g. USD.",
}


def _description(type_: str, description: str | None) -> str | None:
    parts = [part for part in (description, _TYPE_HINT.get(type_)) if part]
    return " ".join(parts) or None


def _object_schema(fields: list[FieldDef], *, nullable: bool) -> dict[str, Any]:
    return {
        "type": ["object", "null"] if nullable else "object",
        "properties": {field.key: _field_schema(field) for field in fields},
        "required": [field.key for field in fields],
        "additionalProperties": False,
    }


def _typed(type_: str, *, nullable: bool, values: list[str] | None) -> dict[str, Any]:
    json_type = _JSON_TYPE[type_]
    schema: dict[str, Any] = {"type": [json_type, "null"] if nullable else json_type}
    if values is not None:
        schema["enum"] = [*values, None] if nullable else list(values)
    return schema


def _item_schema(item: ItemDef) -> dict[str, Any]:
    if item.fields is not None:
        schema = _object_schema(item.fields, nullable=False)
    else:
        schema = _typed(item.type, nullable=False, values=item.values)
    description = _description(item.type, item.description)
    return {**schema, "description": description} if description else schema


def _field_schema(field: FieldDef) -> dict[str, Any]:
    if field.fields is not None:
        schema = _object_schema(field.fields, nullable=True)
    elif field.items is not None:
        schema = {"type": ["array", "null"], "items": _item_schema(field.items)}
    else:
        schema = _typed(field.type, nullable=True, values=field.values)
    description = _description(field.type, field.description)
    return {**schema, "description": description} if description else schema


def compile_schema(definition: TemplateDefinition) -> dict[str, Any]:
    """The portable schema of a definition. Deterministic: same definition, same output."""
    schema = _object_schema(definition.fields, nullable=False)
    assert_portable(schema)
    return schema


class NonPortableSchemaError(ValueError):
    pass


def assert_portable(schema: dict[str, Any], path: str = "$") -> None:
    """Raise if `schema` uses anything outside the portable subset (§10.2)."""
    unknown = set(schema) - PORTABLE_KEYWORDS
    if unknown:
        raise NonPortableSchemaError(f"{path}: keywords outside the portable subset: {', '.join(sorted(unknown))}")
    types = schema.get("type")
    type_list = types if isinstance(types, list) else [types]
    if not type_list or any(t not in PORTABLE_TYPES for t in type_list):
        raise NonPortableSchemaError(f"{path}: unsupported type {types!r}")
    if len(type_list) > 2 or (len(type_list) == 2 and "null" not in type_list):
        raise NonPortableSchemaError(f"{path}: only [<type>, 'null'] unions are portable")
    if "object" in type_list:
        properties = schema.get("properties")
        if not isinstance(properties, dict) or schema.get("additionalProperties") is not False:
            raise NonPortableSchemaError(f"{path}: objects need properties and additionalProperties: false")
        if schema.get("required") != list(properties):
            raise NonPortableSchemaError(f"{path}: every property must be required, in order")
        for key, child in properties.items():
            assert_portable(child, f"{path}.{key}")
    if "array" in type_list:
        items = schema.get("items")
        if not isinstance(items, dict):
            raise NonPortableSchemaError(f"{path}: arrays need an items schema")
        assert_portable(items, f"{path}[]")
