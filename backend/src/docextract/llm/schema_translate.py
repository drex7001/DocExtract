"""Portable schema (§10.2) → each provider's structured-output dialect.

The portable schema is already the common subset, so most translations are copies; the differences:

- **OpenAI** (Structured Outputs, strict): accepted as is (`["type", "null"]` unions, nullable enums
  with a `null` member).
- **Anthropic**: strict JSON outputs allow at most 16 union-typed parameters and 24 optional ones per
  request (the API answers 400 above that). Every template field is nullable (D-026), so larger
  templates (the built-in invoice has 21 nullable fields) go through a forced tool call without
  `strict`, and the router validates the output like any JSON-mode result (D-028).
- **Gemini** (`response_json_schema`): a nullable enum becomes `anyOf: [enum, null]`, because a `null`
  member inside `enum` is not accepted there and dropping it would force the model to pick a value.
- **OpenAI-compatible servers**: strict `json_schema` when the server supports it
  (`options.structured_outputs`, default true), else JSON mode with the schema in the prompt.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Literal

ANTHROPIC_MAX_UNION_PARAMETERS = 16
ANTHROPIC_MAX_OPTIONAL_PARAMETERS = 24

Mode = Literal["json_schema", "tool", "json_object"]


@dataclass(frozen=True)
class Translated:
    schema: dict[str, Any]
    mode: Mode

    @property
    def strict(self) -> bool:
        """The provider guarantees the output matches the schema."""
        return self.mode == "json_schema"


def _is_union(schema: dict[str, Any]) -> bool:
    types = schema.get("type")
    return (isinstance(types, list) and len(types) > 1) or "anyOf" in schema


def _children(schema: dict[str, Any]) -> list[dict[str, Any]]:
    children = list((schema.get("properties") or {}).values())
    if isinstance(schema.get("items"), dict):
        children.append(schema["items"])
    children.extend(option for option in schema.get("anyOf", []) if isinstance(option, dict))
    return children


def union_parameters(schema: dict[str, Any]) -> int:
    """Parameters (properties and array items, at any depth) typed as a union — Anthropic's count."""
    return sum(_is_union(child) + union_parameters(child) for child in _children(schema))


def optional_parameters(schema: dict[str, Any]) -> int:
    required = set(schema.get("required", []))
    own = sum(key not in required for key in (schema.get("properties") or {}))
    return own + sum(optional_parameters(child) for child in _children(schema))


def for_openai(schema: dict[str, Any]) -> Translated:
    return Translated(copy.deepcopy(schema), "json_schema")


def for_anthropic(schema: dict[str, Any]) -> Translated:
    fits = (
        union_parameters(schema) <= ANTHROPIC_MAX_UNION_PARAMETERS
        and optional_parameters(schema) <= ANTHROPIC_MAX_OPTIONAL_PARAMETERS
    )
    return Translated(copy.deepcopy(schema), "json_schema" if fits else "tool")


def _gemini(schema: dict[str, Any]) -> dict[str, Any]:
    out = {key: value for key, value in schema.items() if key not in ("properties", "items")}
    if "properties" in schema:
        out["properties"] = {key: _gemini(child) for key, child in schema["properties"].items()}
    if "items" in schema:
        out["items"] = _gemini(schema["items"])
    types = schema.get("type")
    if "enum" in schema and isinstance(types, list) and "null" in types:
        base = next(t for t in types if t != "null")
        values = [value for value in schema["enum"] if value is not None]
        out = {"anyOf": [{"type": base, "enum": values}, {"type": "null"}]}
        if "description" in schema:
            out["description"] = schema["description"]
    return out


def for_gemini(schema: dict[str, Any]) -> Translated:
    return Translated(_gemini(schema), "json_schema")


def for_openai_compat(schema: dict[str, Any], *, structured_outputs: bool = True) -> Translated:
    return Translated(copy.deepcopy(schema), "json_schema" if structured_outputs else "json_object")
