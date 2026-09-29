"""Portable schema → provider dialects (§10.2), for every built-in template and a small one."""

from __future__ import annotations

from typing import Any

import pytest

from docextract.config import TEMPLATES_DIR
from docextract.jsonutil import loads
from docextract.llm.schema_translate import (
    ANTHROPIC_MAX_UNION_PARAMETERS,
    for_anthropic,
    for_gemini,
    for_openai,
    for_openai_compat,
    optional_parameters,
    union_parameters,
)
from docextract.templates.compiler import assert_portable, compile_schema
from docextract.templates.definition import TemplateDefinition

BUILTINS = sorted((TEMPLATES_DIR / "builtin").glob("*.json"))
SMALL = TemplateDefinition.model_validate(
    {
        "name": "Receipt total",
        "document_type": "receipt",
        "fields": [
            {"key": "merchant", "type": "string", "required": True},
            {"key": "total", "type": "money", "required": True},
            {"key": "category", "type": "enum", "values": ["travel", "meals"]},
        ],
    }
)


def _walk(schema: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = [schema]
    for child in (schema.get("properties") or {}).values():
        nodes += _walk(child)
    if isinstance(schema.get("items"), dict):
        nodes += _walk(schema["items"])
    for option in schema.get("anyOf", []):
        nodes += _walk(option)
    return nodes


@pytest.fixture(params=[path.stem for path in BUILTINS])
def builtin_schema(request: pytest.FixtureRequest) -> dict[str, Any]:
    definition = TemplateDefinition.model_validate(
        loads((TEMPLATES_DIR / "builtin" / f"{request.param}.json").read_bytes())
    )
    return compile_schema(definition)


def test_there_are_builtins() -> None:
    assert BUILTINS, "no built-in templates found"


def test_openai_is_the_portable_schema_unchanged_and_strict(builtin_schema: dict[str, Any]) -> None:
    translated = for_openai(builtin_schema)
    assert translated.mode == "json_schema"
    assert translated.strict
    assert translated.schema == builtin_schema
    assert translated.schema is not builtin_schema  # a copy: adapters can't mutate the template's schema
    assert_portable(translated.schema)
    for node in _walk(translated.schema):
        if "properties" in node:
            assert node["additionalProperties"] is False
            assert node["required"] == list(node["properties"])


def test_union_and_optional_counts() -> None:
    schema = compile_schema(SMALL)
    # merchant, total, category are nullable (D-026): three unions, no optional parameters
    assert union_parameters(schema) == 3
    assert optional_parameters(schema) == 0


def test_anthropic_strict_when_within_limits_else_forced_tool() -> None:
    small = for_anthropic(compile_schema(SMALL))
    assert small.mode == "json_schema"
    assert small.strict


def test_anthropic_builtins_over_the_union_limit_use_the_tool_path(builtin_schema: dict[str, Any]) -> None:
    translated = for_anthropic(builtin_schema)
    unions = union_parameters(builtin_schema)
    expected = "json_schema" if unions <= ANTHROPIC_MAX_UNION_PARAMETERS else "tool"
    assert translated.mode == expected
    assert translated.schema == builtin_schema
    if translated.mode == "tool":
        assert not translated.strict


def test_invoice_exceeds_anthropics_union_limit() -> None:
    invoice = TemplateDefinition.model_validate(loads((TEMPLATES_DIR / "builtin" / "invoice.json").read_bytes()))
    assert union_parameters(compile_schema(invoice)) > ANTHROPIC_MAX_UNION_PARAMETERS
    assert for_anthropic(compile_schema(invoice)).mode == "tool"


def test_gemini_nullable_enum_becomes_any_of(builtin_schema: dict[str, Any]) -> None:
    translated = for_gemini(builtin_schema)
    assert translated.strict
    for node in _walk(translated.schema):
        if "enum" in node:
            assert None not in node["enum"], "Gemini enums carry no null member"
    small = for_gemini(compile_schema(SMALL))
    category = small.schema["properties"]["category"]
    assert category["anyOf"] == [{"type": "string", "enum": ["travel", "meals"]}, {"type": "null"}]
    assert small.schema["properties"]["merchant"] == {"type": ["string", "null"]}


def test_openai_compatible_modes(builtin_schema: dict[str, Any]) -> None:
    assert for_openai_compat(builtin_schema).mode == "json_schema"
    json_mode = for_openai_compat(builtin_schema, structured_outputs=False)
    assert json_mode.mode == "json_object"
    assert not json_mode.strict
