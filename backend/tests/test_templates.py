"""Templates (ARCHITECTURE.md §11, Appendix B): definition limits and reference checks, the compiler's
portable schema, the committed meta-schema, the built-in upsert run by `docextract migrate`, and
tenant visibility (built-ins shared, custom templates private)."""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from docextract import jsonutil
from docextract.config import TEMPLATES_DIR
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.ids import uuid7
from docextract.orgs.models import Organization
from docextract.templates.builtins import canonical_definition, load_builtin_files, sync_builtin_templates
from docextract.templates.compiler import NonPortableSchemaError, assert_portable, compile_schema
from docextract.templates.definition import MAX_FIELDS, TemplateDefinition
from docextract.templates.metaschema import META_SCHEMA_FILE, render
from docextract.templates.models import Template, TemplateVersion
from docextract.templates.service import default_template_key, list_templates, resolve_template

from .conftest import unique_slug

INVOICE = TEMPLATES_DIR / "builtin" / "invoice.json"


def _definition(
    fields: list[dict[str, Any]], rules: list[dict[str, Any]] | None = None, **extra: Any
) -> TemplateDefinition:
    return TemplateDefinition.model_validate(
        {"name": "T", "document_type": "test", "fields": fields, "rules": rules or [], **extra}
    )


def _invoice() -> TemplateDefinition:
    return TemplateDefinition.model_validate(jsonutil.loads(INVOICE.read_bytes()))


# ---- definition -------------------------------------------------------------------------------------


def test_invoice_builtin_is_valid() -> None:
    definition = _invoice()
    assert definition.document_type == "invoice"
    assert [rule.id for rule in definition.rules] == ["lines_sum", "totals_add", "line_amounts", "due_after_issue"]


def test_the_four_first_release_builtins() -> None:
    """§1.2: invoice, credit note, receipt and purchase order, each telling the classifier what it covers."""
    definitions = load_builtin_files(TEMPLATES_DIR)
    assert sorted(definitions) == ["credit_note", "invoice", "purchase_order", "receipt"]
    for key, definition in definitions.items():
        assert definition.document_type == key
        assert definition.description is not None
        assert definition.instructions is not None
        assert any(field.required for field in definition.fields)
        assert_portable(compile_schema(definition))


def test_template_description_is_optional_and_capped() -> None:
    assert _definition([{"key": "a", "type": "string"}]).description is None
    assert _definition([{"key": "a", "type": "string"}], description="Bills of lading").description == "Bills of lading"
    with pytest.raises(ValidationError, match="300"):
        _definition([{"key": "a", "type": "string"}], description="x" * 301)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ([{"key": "a", "type": "enum"}], "`values` is required"),
        ([{"key": "a", "type": "string", "values": ["x"]}], "`values` is required"),
        ([{"key": "a", "type": "enum", "values": ["x", "x"]}], "unique"),
        ([{"key": "a", "type": "enum", "values": [str(n) for n in range(101)]}], "1 to 100"),
        ([{"key": "a", "type": "object"}], "`fields` is required"),
        ([{"key": "a", "type": "object", "fields": []}], "at least one field"),
        ([{"key": "a", "type": "array"}], "`items` is required"),
        ([{"key": "a", "type": "array", "items": {"type": "array"}}], "arrays of arrays"),
        ([{"key": "a", "type": "string"}, {"key": "a", "type": "number"}], "duplicate field keys a"),
        ([{"key": "Bad-Key", "type": "string"}], "pattern"),
        ([{"key": "a", "type": "string", "description": "x" * 301}], "300"),
        ([{"key": "a", "type": "decimal"}], "type"),
        ([{"key": "a", "type": "string", "unexpected": 1}], "Extra inputs"),
    ],
)
def test_invalid_fields_are_rejected(fields: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _definition(fields)


def test_field_count_and_depth_limits() -> None:
    _definition([{"key": f"f{n}", "type": "string"} for n in range(MAX_FIELDS)])
    with pytest.raises(ValidationError, match="at most 80 fields"):
        _definition([{"key": f"f{n}", "type": "string"} for n in range(MAX_FIELDS + 1)])

    level3 = {"key": "c", "type": "object", "fields": [{"key": "d", "type": "string"}]}
    nested = {
        "key": "a",
        "type": "object",
        "fields": [
            {"key": "b", "type": "array", "items": {"type": "object", "fields": [{"key": "c", "type": "string"}]}}
        ],
    }
    _definition([nested])  # a (1) → b[] (2) → c (3)
    too_deep = {"key": "a", "type": "object", "fields": [{"key": "b", "type": "object", "fields": [level3]}]}
    with pytest.raises(ValidationError, match="at most 3 levels"):
        _definition([too_deep])
    with pytest.raises(ValidationError, match="2000"):
        _definition([{"key": "a", "type": "string"}], instructions="x" * 2001)


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        (
            {"id": "r", "type": "sum_equals", "array": "lines", "item_field": "amount", "target": "nope"},
            "no field 'nope'",
        ),
        (
            {"id": "r", "type": "sum_equals", "array": "total", "item_field": "amount", "target": "total"},
            "expected array",
        ),
        (
            {"id": "r", "type": "sum_equals", "array": "tags", "item_field": "amount", "target": "total"},
            "array of objects",
        ),
        (
            {"id": "r", "type": "sum_equals", "array": "lines", "item_field": "description", "target": "total"},
            "must be numeric",
        ),
        ({"id": "r", "type": "add_equals", "operands": ["-name"], "target": "total"}, "field 'name' is string"),
        ({"id": "r", "type": "date_order", "earlier": "total", "later": "issued"}, "field 'total' is money"),
        ({"id": "r", "type": "regex", "field": "name", "pattern": "("}, "not a valid RE2 regular expression"),
        ({"id": "r", "type": "regex", "field": "name", "pattern": r"(a)\1"}, "invalid escape sequence"),
        ({"id": "r", "type": "regex", "field": "name", "pattern": "(?=a)b"}, "invalid perl operator"),
        ({"id": "r", "type": "regex", "field": "name", "pattern": "a{1000}{1000}"}, "bad repetition operator"),
        ({"id": "r", "type": "range", "field": "total"}, "set `min`, `max` or both"),
        ({"id": "r", "type": "range", "field": "total", "min": 5, "max": 1}, "greater than"),
        ({"id": "r", "type": "iso_currency", "field": "total"}, "field 'total' is money"),
        (
            {"id": "r", "type": "multiply_equals", "array": "lines", "factors": ["amount", "x"], "target": "amount"},
            "no field 'x'",
        ),
        ({"id": "r", "type": "unknown_rule", "field": "total"}, "unknown_rule"),
    ],
)
def test_rule_references_are_checked(rule: dict[str, Any], message: str) -> None:
    fields = [
        {"key": "name", "type": "string"},
        {"key": "issued", "type": "date"},
        {"key": "tags", "type": "array", "items": {"type": "string"}},
        {
            "key": "lines",
            "type": "array",
            "items": {
                "type": "object",
                "fields": [{"key": "description", "type": "string"}, {"key": "amount", "type": "money"}],
            },
        },
        {"key": "total", "type": "money"},
    ]
    with pytest.raises(ValidationError, match=message):
        _definition(fields, [rule])


def test_duplicate_rule_ids_are_rejected() -> None:
    rule = {"id": "r", "type": "range", "field": "total", "min": 0}
    with pytest.raises(ValidationError, match="duplicate rule ids: r"):
        _definition([{"key": "total", "type": "money"}], [rule, rule])


def test_meta_schema_is_committed_and_current() -> None:
    assert META_SCHEMA_FILE.read_text() == render(), "run `make openapi` to regenerate templates/template.schema.json"
    schema = json.loads(META_SCHEMA_FILE.read_text())
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert set(schema["properties"]) >= {"name", "document_type", "instructions", "fields", "rules", "review_policy"}


# ---- compiler ---------------------------------------------------------------------------------------


def test_invoice_compiles_to_the_portable_schema() -> None:
    schema = compile_schema(_invoice())
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert schema["required"] == list(schema["properties"])
    props = schema["properties"]
    # Every field is nullable, required ones too (D-026).
    assert props["invoice_number"] == {
        "type": ["string", "null"],
        "description": "Invoice number or reference as printed.",
    }
    assert props["invoice_date"]["type"] == ["string", "null"]
    assert props["invoice_date"]["description"].endswith("ISO 8601 date YYYY-MM-DD.")
    assert props["total"]["type"] == ["number", "null"]
    assert props["currency"]["description"].endswith("ISO 4217 currency code, e.g. USD.")
    vendor = props["vendor"]
    assert vendor["type"] == ["object", "null"]
    assert vendor["required"] == ["name", "tax_id", "address"]
    assert vendor["additionalProperties"] is False
    lines = props["line_items"]
    assert lines["type"] == ["array", "null"]
    assert lines["items"]["type"] == "object"  # elements themselves are never null
    assert lines["items"]["properties"]["quantity"] == {
        "type": ["number", "null"],
        "description": "Quantity, if printed.",
    }
    text_dump = json.dumps(schema)
    for keyword in ('"pattern"', '"format"', '"$ref"', '"oneOf"', '"anyOf"', '"minimum"'):
        assert keyword not in text_dump
    assert compile_schema(_invoice()) == schema  # deterministic


def test_enum_and_scalar_arrays() -> None:
    schema = compile_schema(
        _definition(
            [
                {"key": "center", "type": "enum", "values": ["OPS", "IT"], "required": True},
                {"key": "tags", "type": "array", "items": {"type": "string"}},
                {"key": "count", "type": "integer"},
                {"key": "ok", "type": "boolean"},
            ]
        )
    )
    props = schema["properties"]
    assert props["center"] == {"type": ["string", "null"], "enum": ["OPS", "IT", None]}
    assert props["tags"] == {"type": ["array", "null"], "items": {"type": "string"}}
    assert props["count"] == {"type": ["integer", "null"]}
    assert props["ok"] == {"type": ["boolean", "null"]}


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "string", "pattern": "^a"},
        {"type": "string", "format": "date"},
        {"type": ["string", "number"]},
        {"type": "object", "properties": {"a": {"type": "string"}}, "required": [], "additionalProperties": False},
        {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]},
        {"type": "array"},
        {"type": "decimal"},
        {"$ref": "#/defs/x"},
    ],
)
def test_portable_checker_rejects_the_rest(schema: dict[str, Any]) -> None:
    with pytest.raises(NonPortableSchemaError):
        assert_portable(schema)


# ---- built-ins in the database ------------------------------------------------------------------------


async def test_migrate_upserts_the_invoice_builtin(app_db: Database, admin_db: Database) -> None:
    async with admin_db.sessionmaker() as session:
        template = (
            await session.execute(select(Template).where(Template.organization_id.is_(None), Template.key == "invoice"))
        ).scalar_one()
        versions = (
            (await session.execute(select(TemplateVersion).where(TemplateVersion.template_id == template.id)))
            .scalars()
            .all()
        )
    assert template.is_default
    assert template.archived_at is None
    assert [(v.status, v.organization_id) for v in versions] == [("published", None)]
    assert versions[0].definition == canonical_definition(_invoice())
    assert versions[0].compiled_schema == compile_schema(_invoice())


async def test_builtin_sync_is_idempotent_versions_changes_and_archives(admin_db: Database, tmp_path: Path) -> None:
    shutil.copytree(TEMPLATES_DIR / "builtin", tmp_path / "builtin")
    key = f"probe_{uuid.uuid4().hex[:8]}"
    probe = {"name": "Probe", "document_type": "probe", "fields": [{"key": "a", "type": "string"}]}
    (tmp_path / "builtin" / f"{key}.json").write_text(json.dumps(probe))

    first = await sync_builtin_templates(admin_db, tmp_path)
    assert key in first.created
    again = await sync_builtin_templates(admin_db, tmp_path)
    assert key in again.unchanged
    assert again.created == again.new_versions == []

    probe["fields"].append({"key": "b", "type": "money"})
    (tmp_path / "builtin" / f"{key}.json").write_text(json.dumps(probe))
    changed = await sync_builtin_templates(admin_db, tmp_path)
    assert changed.new_versions == [key]

    (tmp_path / "builtin" / f"{key}.json").unlink()
    removed = await sync_builtin_templates(admin_db, tmp_path)
    assert removed.archived == [key]
    async with admin_db.sessionmaker() as session:
        versions = (
            (
                await session.execute(
                    select(TemplateVersion.version)
                    .join(Template)
                    .where(Template.key == key)
                    .order_by(TemplateVersion.version)
                )
            )
            .scalars()
            .all()
        )
    assert versions == [1, 2]


def test_invalid_builtin_file_fails_loudly(tmp_path: Path) -> None:
    (tmp_path / "builtin").mkdir()
    (tmp_path / "builtin" / "broken.json").write_text('{"name": "x"}')
    with pytest.raises(ValueError, match=r"broken\.json is invalid"):
        load_builtin_files(tmp_path)


# ---- tenant visibility ----------------------------------------------------------------------------------


async def _org(admin_db: Database, settings: dict[str, Any] | None = None) -> uuid.UUID:
    org_id = uuid7()
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Organization(id=org_id, name="T", slug=unique_slug("tpl"), settings=settings or {}))
    return org_id


async def _custom_template(app_db: Database, org_id: uuid.UUID, key: str, name: str = "Custom") -> None:
    definition = TemplateDefinition.model_validate(
        {"name": name, "document_type": "custom", "fields": [{"key": "x", "type": "string"}]}
    )
    async with tenant_session(app_db, org_id) as session:
        template = Template(id=uuid7(), organization_id=org_id, key=key, name=name, document_type="custom")
        session.add(template)
        await session.flush()
        session.add(
            TemplateVersion(
                template_id=template.id,
                organization_id=org_id,
                version=1,
                definition=canonical_definition(definition),
                compiled_schema=compile_schema(definition),
                status="published",
            )
        )


async def test_custom_templates_are_private_and_shadow_builtins(app_db: Database, admin_db: Database) -> None:
    org_a, org_b = await _org(admin_db), await _org(admin_db)
    await _custom_template(app_db, org_a, "po_custom")
    await _custom_template(app_db, org_a, "invoice", name="Our invoice")

    async with tenant_session(app_db, org_a) as session:
        keys_a = {t.key: t for t in await list_templates(session)}
        own_invoice = await resolve_template(session, "invoice")
    async with tenant_session(app_db, org_b) as session:
        keys_b = {t.key: t for t in await list_templates(session)}
        builtin_invoice = await resolve_template(session, "invoice")
        assert await resolve_template(session, "po_custom") is None
        # A deliberately unscoped query still sees only built-ins + own rows.
        visible = set((await session.execute(text("SELECT organization_id FROM templates"))).scalars())
    assert visible == {None}
    assert "po_custom" in keys_a
    assert "po_custom" not in keys_b
    assert own_invoice is not None
    assert (own_invoice.built_in, own_invoice.name) == (False, "Our invoice")
    assert keys_a["invoice"].name == "Our invoice"
    assert builtin_invoice is not None
    assert (builtin_invoice.built_in, builtin_invoice.key) == (True, "invoice")


async def test_version_pinning(app_db: Database, admin_db: Database) -> None:
    org = await _org(admin_db)
    async with tenant_session(app_db, org) as session:
        assert (await resolve_template(session, "invoice", 1)) is not None
        assert (await resolve_template(session, "invoice", 999)) is None
        assert (await resolve_template(session, "nope")) is None


async def test_app_role_cannot_write_builtins(app_db: Database, admin_db: Database) -> None:
    org = await _org(admin_db)

    async def insert_builtin() -> None:
        async with tenant_session(app_db, org) as session:
            session.add(Template(id=uuid7(), organization_id=None, key="evil", name="Evil", document_type="x"))
            await session.flush()

    with pytest.raises(DBAPIError, match="row-level security"):
        await insert_builtin()
    async with tenant_session(app_db, org) as session:
        updated = await session.execute(text("UPDATE templates SET name = 'pwned' WHERE organization_id IS NULL"))
        assert updated.rowcount == 0  # type: ignore[attr-defined]


async def test_default_template_key(app_db: Database, admin_db: Database) -> None:
    plain = await _org(admin_db)
    configured = await _org(admin_db, {"processing": {"default_template": "auto"}})
    async with tenant_session(app_db, plain) as session:
        assert await default_template_key(session, plain) == "invoice"
    async with tenant_session(app_db, configured) as session:
        assert await default_template_key(session, configured) == "auto"
