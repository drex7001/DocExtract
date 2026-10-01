"""Template definitions (ARCHITECTURE.md §11, Appendix B): the client-controlled output structure.

A definition lists fields (B.2 types, nested objects and arrays), validation rules (B.4) and the
review policy; an optional `description` says which documents it is for (auto-classification, D-035).
Limits: ≤ 80 fields in total, nesting depth ≤ 3, enum ≤ 100 values, description ≤ 300 characters,
instructions ≤ 2,000 characters. Rule references are checked against the fields
when the definition is parsed, so a stored definition never points at a field that isn't there.

`templates/template.schema.json` is this model's JSON Schema (the meta-schema), kept in sync by
a test.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from docextract.templates.patterns import compile_pattern

MAX_FIELDS = 80
MAX_DEPTH = 3
MAX_ENUM_VALUES = 100
MAX_DESCRIPTION = 300
MAX_INSTRUCTIONS = 2000
MAX_RULES = 50
MAX_REGEX_LENGTH = 200

FieldType = Literal[
    "string", "number", "integer", "money", "date", "datetime", "currency", "boolean", "enum", "object", "array"
]
NUMERIC_TYPES = frozenset({"number", "integer", "money"})
DATE_TYPES = frozenset({"date", "datetime"})
TEXT_TYPES = frozenset({"string", "currency", "enum", "date", "datetime"})
SCALAR_TYPES = frozenset({"string", "number", "integer", "money", "date", "datetime", "currency", "boolean", "enum"})

Key = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
# A dotted path through objects ("vendor.tax_id"); arrays are addressed by array rules instead.
Path = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}(\.[a-z][a-z0-9_]{0,63}){0,2}$")]
Description = Annotated[str, StringConstraints(max_length=MAX_DESCRIPTION)]
Tolerance = Annotated[Decimal, Field(ge=0, le=1000, allow_inf_nan=False)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ItemDef(_Model):
    """The element of an `array` field: an object with `fields`, or a scalar type."""

    type: FieldType
    description: Description | None = None
    values: list[Annotated[str, StringConstraints(min_length=1, max_length=100)]] | None = None
    fields: list[FieldDef] | None = None


class FieldDef(_Model):
    key: Key
    type: FieldType
    description: Description | None = None
    required: bool = False
    values: list[Annotated[str, StringConstraints(min_length=1, max_length=100)]] | None = Field(
        default=None, description="Allowed values of an `enum` field."
    )
    fields: list[FieldDef] | None = Field(default=None, description="Sub-fields of an `object` field.")
    items: ItemDef | None = Field(default=None, description="Element definition of an `array` field.")

    @model_validator(mode="after")
    def _shape_matches_type(self) -> FieldDef:
        _check_shape(self.key, self.type, self.values, self.fields, self.items)
        return self


def _check_shape(
    key: str, type_: str, values: list[str] | None, fields: list[FieldDef] | None, items: ItemDef | None
) -> None:
    if (type_ == "enum") != (values is not None):
        raise ValueError(f"{key}: `values` is required for enum fields and only allowed there")
    if values is not None:
        if not 1 <= len(values) <= MAX_ENUM_VALUES:
            raise ValueError(f"{key}: an enum needs 1 to {MAX_ENUM_VALUES} values")
        if len(set(values)) != len(values):
            raise ValueError(f"{key}: enum values must be unique")
    if (type_ == "object") != (fields is not None):
        raise ValueError(f"{key}: `fields` is required for object fields and only allowed there")
    if fields is not None:
        if not fields:
            raise ValueError(f"{key}: an object needs at least one field")
        _check_unique_keys(key, fields)
    if (type_ == "array") != (items is not None):
        raise ValueError(f"{key}: `items` is required for array fields and only allowed there")
    if items is not None:
        if items.type == "array":
            raise ValueError(f"{key}: arrays of arrays are not supported")
        _check_shape(f"{key}[]", items.type, items.values, items.fields, None)


def _check_unique_keys(where: str, fields: list[FieldDef]) -> None:
    keys = [field.key for field in fields]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        raise ValueError(f"{where}: duplicate field keys {', '.join(duplicates)}")


# ---- rules (Appendix B.4) ---------------------------------------------------------------------------


class _Rule(_Model):
    id: Key
    severity: Literal["error", "warning"] = "error"
    description: Description | None = None


class SumEqualsRule(_Rule):
    """Σ array[].item_field = target (e.g. line amounts add up to the subtotal)."""

    type: Literal["sum_equals"]
    array: Path
    item_field: Key
    target: Path
    tolerance: Tolerance = Decimal("0.01")


class AddEqualsRule(_Rule):
    """Σ operands = target; an operand prefixed with `-` is subtracted. Null operands count as 0."""

    type: Literal["add_equals"]
    operands: list[Annotated[str, StringConstraints(pattern=r"^-?[a-z][a-z0-9_.]{0,200}$")]] = Field(
        min_length=1, max_length=10
    )
    target: Path
    tolerance: Tolerance = Decimal("0.01")


class MultiplyEqualsRule(_Rule):
    """Π factors = target, per item of `array` (quantity * unit_price = amount), or on top-level
    fields when `array` is omitted."""

    type: Literal["multiply_equals"]
    array: Path | None = None
    factors: list[Key] = Field(min_length=2, max_length=5)
    target: Key
    tolerance: Tolerance = Decimal("0.01")


class DateOrderRule(_Rule):
    type: Literal["date_order"]
    earlier: Path
    later: Path
    allow_equal: bool = True


class RegexRule(_Rule):
    type: Literal["regex"]
    field: Path
    pattern: Annotated[str, StringConstraints(min_length=1, max_length=MAX_REGEX_LENGTH)]

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, value: str) -> str:
        compile_pattern(value)  # RE2 syntax (D-035); a PatternError is a ValueError
        return value


class RangeRule(_Rule):
    type: Literal["range"]
    field: Path
    min: Annotated[Decimal, Field(allow_inf_nan=False)] | None = None
    max: Annotated[Decimal, Field(allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def _bounds(self) -> RangeRule:
        if self.min is None and self.max is None:
            raise ValueError(f"rule {self.id}: set `min`, `max` or both")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"rule {self.id}: `min` is greater than `max`")
        return self


class RequiredIfRule(_Rule):
    """`field` must be present when `if_field` is present (and equals `if_equals`, when given)."""

    type: Literal["required_if"]
    field: Path
    if_field: Path
    if_equals: str | Decimal | bool | None = None


class OneOfPresentRule(_Rule):
    type: Literal["one_of_present"]
    fields: list[Path] = Field(min_length=2, max_length=10)


class IsoCurrencyRule(_Rule):
    type: Literal["iso_currency"]
    field: Path


Rule = Annotated[
    SumEqualsRule
    | AddEqualsRule
    | MultiplyEqualsRule
    | DateOrderRule
    | RegexRule
    | RangeRule
    | RequiredIfRule
    | OneOfPresentRule
    | IsoCurrencyRule,
    Field(discriminator="type"),
]

ReviewTrigger = Literal["validation_error", "validation_warning", "missing_required"]


def _default_review_triggers() -> list[ReviewTrigger]:
    return ["validation_error", "missing_required"]


class ReviewPolicy(_Model):
    require_review_on: list[ReviewTrigger] = Field(default_factory=_default_review_triggers)


class TemplateDefinition(_Model):
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    document_type: Key
    description: Description | None = Field(
        default=None,
        description="Which documents the template is for; auto-classification reads it (D-035).",
    )
    instructions: Annotated[str, StringConstraints(max_length=MAX_INSTRUCTIONS)] | None = None
    fields: list[FieldDef] = Field(min_length=1)
    rules: list[Rule] = Field(default_factory=list, max_length=MAX_RULES)
    review_policy: ReviewPolicy = Field(default_factory=ReviewPolicy)

    @model_validator(mode="after")
    def _limits_and_references(self) -> TemplateDefinition:
        _check_unique_keys("template", self.fields)
        total = sum(1 for _ in iter_fields(self.fields))
        if total > MAX_FIELDS:
            raise ValueError(f"a template can have at most {MAX_FIELDS} fields in total (this one has {total})")
        depth = max(entry.depth for entry in iter_fields(self.fields))
        if depth > MAX_DEPTH:
            raise ValueError(f"fields can be nested at most {MAX_DEPTH} levels deep")
        rule_ids = [rule.id for rule in self.rules]
        duplicates = sorted({rule_id for rule_id in rule_ids if rule_ids.count(rule_id) > 1})
        if duplicates:
            raise ValueError(f"duplicate rule ids: {', '.join(duplicates)}")
        for rule in self.rules:
            _check_rule_references(self, rule)
        return self

    def field_at(self, path: str) -> FieldDef | None:
        """The field a dotted path names (objects only; never inside an array)."""
        fields: list[FieldDef] | None = self.fields
        found: FieldDef | None = None
        for part in path.split("."):
            found = next((field for field in fields or [] if field.key == part), None)
            if found is None:
                return None
            fields = found.fields
        return found


@dataclass(frozen=True)
class FieldEntry:
    path: str  # "vendor.name", "line_items[].amount"
    field: FieldDef | ItemDef
    depth: int


def iter_fields(fields: list[FieldDef], prefix: str = "", depth: int = 1) -> Iterator[FieldEntry]:
    """Every field, depth-first; array items appear as `<array>[]` with their own sub-fields."""
    for field in fields:
        path = f"{prefix}{field.key}"
        yield FieldEntry(path, field, depth)
        if field.fields is not None:
            yield from iter_fields(field.fields, f"{path}.", depth + 1)
        if field.items is not None and field.items.fields is not None:
            yield from iter_fields(field.items.fields, f"{path}[].", depth + 1)


def _field(definition: TemplateDefinition, rule_id: str, path: str, allowed: frozenset[str]) -> FieldDef:
    field = definition.field_at(path)
    if field is None:
        raise ValueError(f"rule {rule_id}: no field {path!r}")
    if field.type not in allowed:
        raise ValueError(f"rule {rule_id}: field {path!r} is {field.type}; expected {' or '.join(sorted(allowed))}")
    return field


def _item_fields(definition: TemplateDefinition, rule_id: str, array_path: str) -> list[FieldDef]:
    array = _field(definition, rule_id, array_path, frozenset({"array"}))
    assert array.items is not None
    if array.items.fields is None:
        raise ValueError(f"rule {rule_id}: {array_path!r} must be an array of objects")
    return array.items.fields


def _item_field(fields: list[FieldDef], rule_id: str, array_path: str, key: str) -> FieldDef:
    field = next((item for item in fields if item.key == key), None)
    if field is None:
        raise ValueError(f"rule {rule_id}: no field {key!r} in {array_path!r} items")
    if field.type not in NUMERIC_TYPES:
        raise ValueError(f"rule {rule_id}: {array_path}[].{key} must be numeric")
    return field


def _check_rule_references(definition: TemplateDefinition, rule: Rule) -> None:
    rid = rule.id
    match rule:
        case SumEqualsRule():
            _item_field(_item_fields(definition, rid, rule.array), rid, rule.array, rule.item_field)
            _field(definition, rid, rule.target, NUMERIC_TYPES)
        case AddEqualsRule():
            for operand in rule.operands:
                _field(definition, rid, operand.removeprefix("-"), NUMERIC_TYPES)
            _field(definition, rid, rule.target, NUMERIC_TYPES)
        case MultiplyEqualsRule():
            if rule.array is not None:
                fields = _item_fields(definition, rid, rule.array)
                for key in [*rule.factors, rule.target]:
                    _item_field(fields, rid, rule.array, key)
            else:
                for key in [*rule.factors, rule.target]:
                    _field(definition, rid, key, NUMERIC_TYPES)
        case DateOrderRule():
            _field(definition, rid, rule.earlier, DATE_TYPES)
            _field(definition, rid, rule.later, DATE_TYPES)
        case RegexRule():
            _field(definition, rid, rule.field, TEXT_TYPES)
        case RangeRule():
            _field(definition, rid, rule.field, NUMERIC_TYPES)
        case RequiredIfRule():
            _field(definition, rid, rule.field, SCALAR_TYPES | {"object", "array"})
            _field(definition, rid, rule.if_field, SCALAR_TYPES)
        case OneOfPresentRule():
            for path in rule.fields:
                _field(definition, rid, path, SCALAR_TYPES | {"object", "array"})
        case IsoCurrencyRule():
            _field(definition, rid, rule.field, frozenset({"string", "currency"}))


ItemDef.model_rebuild()
FieldDef.model_rebuild()
