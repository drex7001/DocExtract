"""The templates builder's API (`/api/internal/org/templates`, M7): the library and built-in gallery, create /
duplicate, drafts guarded by revisions, the compile preview, publishing immutable versions that uploads then
use, archiving and restoring, replacing a built-in under its own key, permissions and tenant isolation —
through the real app, a real pipeline run on the Fake provider and RLS."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select

from docextract.audit.models import AuditLogEntry
from docextract.auth.permissions import Role
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.extractions.models import Extraction
from docextract.ids import decode_public_id
from docextract.templates import authoring
from docextract.templates.models import Template, TemplateVersion

from .authutil import API, ClientFactory
from .dashboardutil import World, join, make_world, process

BUILT_INS = ["credit_note", "invoice", "purchase_order", "receipt"]

BILL_OF_LADING: dict[str, Any] = {
    "name": "Bill of lading",
    "document_type": "bill_of_lading",
    "description": "A carrier's bill of lading for a shipment.",
    "fields": [
        {"key": "invoice_number", "type": "string", "description": "B/L number.", "required": True},
        {"key": "carrier", "type": "string"},
        {"key": "incoterm", "type": "enum", "values": ["FOB", "CIF", "EXW"]},
        {"key": "total", "type": "money", "required": True},
        {"key": "deposit", "type": "money"},
    ],
    "rules": [
        {"id": "deposit_range", "type": "range", "field": "deposit", "min": "0", "max": "1000.50"},
        {"id": "number_format", "type": "regex", "field": "invoice_number", "pattern": "^[A-Z0-9-]+$"},
    ],
}


async def put(world: World, path: str, **kwargs: Any) -> httpx.Response:
    return await world.client.put(f"{API}{path}", headers=world.headers, **kwargs)


async def delete(world: World, path: str, **kwargs: Any) -> httpx.Response:
    return await world.client.delete(f"{API}{path}", headers=world.headers, **kwargs)


async def create(world: World, key: str, **body: Any) -> dict[str, Any]:
    response = await world.post("/org/templates", json={"key": key, **body})
    assert response.status_code == 201, response.text
    detail: dict[str, Any] = response.json()
    return detail


def by_key(library: list[dict[str, Any]], key: str, *, built_in: bool = False) -> dict[str, Any]:
    return next(entry for entry in library if entry["key"] == key and entry["built_in"] == built_in)


async def audit_actions(admin_db: Database, world: World) -> list[str]:
    async with admin_db.sessionmaker() as session:
        rows = await session.execute(
            select(AuditLogEntry.action)
            .where(AuditLogEntry.organization_id == world.org.id, AuditLogEntry.action.like("template.%"))
            .order_by(AuditLogEntry.created_at, AuditLogEntry.id)
        )
        return list(rows.scalars())


# ---- the library -------------------------------------------------------------------------------------


async def test_library_starts_with_the_builtin_gallery(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.REVIEWER)
    library = (await world.get("/org/templates")).json()
    assert [(entry["key"], entry["built_in"]) for entry in library] == [(key, True) for key in BUILT_INS]
    invoice = by_key(library, "invoice", built_in=True)
    assert invoice["version"] == 1
    assert invoice["versions"] == [1]
    assert invoice["is_org_default"] is True
    assert invoice["classify_candidate"] is True
    assert invoice["has_draft"] is False
    assert invoice["field_count"] == 21
    assert invoice["description"].startswith("A supplier invoice")
    assert not any(entry["is_org_default"] for entry in library if entry["key"] != "invoice")

    detail = (await world.get("/org/templates/receipt", params={"built_in": "true"})).json()
    assert detail["published"]["version"] == 1
    assert detail["published"]["definition"]["fields"][0]["key"] == "merchant"
    lines_sum = next(rule for rule in detail["published"]["definition"]["rules"] if rule["id"] == "lines_sum")
    assert lines_sum["tolerance"] == "0.02"  # decimals as strings (D-017)
    assert detail["published"]["schema"]["additionalProperties"] is False
    assert detail["draft"] is None
    assert [row["version"] for row in detail["history"]] == [1]
    # Built-ins are read-only: the org has no `receipt` of its own to change.
    assert (await world.get("/org/templates/receipt")).status_code == 404


# ---- create, draft, publish, use ---------------------------------------------------------------------


async def test_build_publish_and_extract_with_a_custom_template(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    created = await create(world, "bill_of_lading", definition=BILL_OF_LADING)
    assert created["built_in"] is False
    assert (created["version"], created["published"], created["has_draft"]) == (None, None, True)
    assert (created["draft"]["version"], created["draft"]["revision"]) == (1, 1)
    assert created["draft"]["updated_by"] == "Ada Reviewer"
    rule = next(r for r in created["draft"]["definition"]["rules"] if r["id"] == "deposit_range")
    assert (rule["min"], rule["max"]) == ("0", "1000.50")
    assert created["draft"]["schema"]["properties"]["incoterm"]["enum"] == ["FOB", "CIF", "EXW", None]
    library = (await world.get("/org/templates")).json()
    assert library[0]["key"] == "bill_of_lading"  # the org's own templates first
    assert library[0]["version"] is None
    assert library[0]["classify_candidate"] is False  # nothing published yet
    # Not usable before it is published.
    pickers = (await world.get("/templates")).json()
    assert "bill_of_lading" not in [entry["key"] for entry in pickers]

    # Save: the revision guards concurrent edits.
    edited = {**BILL_OF_LADING, "instructions": "Amounts in the shipping currency."}
    saved = await put(world, "/org/templates/bill_of_lading/draft", json={"definition": edited, "revision": 1})
    assert saved.status_code == 200, saved.text
    assert saved.json()["draft"]["revision"] == 2
    assert saved.json()["draft"]["definition"]["instructions"] == "Amounts in the shipping currency."
    stale = await put(world, "/org/templates/bill_of_lading/draft", json={"definition": edited, "revision": 1})
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "draft_conflict"

    invalid = {**BILL_OF_LADING, "fields": [{"key": "incoterm", "type": "enum"}]}
    refused = await put(world, "/org/templates/bill_of_lading/draft", json={"definition": invalid, "revision": 2})
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "invalid_template"
    assert refused.json()["error"]["problems"][0]["path"] == "fields[0]"

    stale_publish = await world.post("/org/templates/bill_of_lading/publish", json={"revision": 1})
    assert stale_publish.status_code == 409
    published = await world.post("/org/templates/bill_of_lading/publish", json={"revision": 2})
    assert published.status_code == 200, published.text
    detail = published.json()
    assert (detail["version"], detail["draft"], detail["has_draft"]) == (1, None, False)
    assert detail["published"]["published_by"] == "Ada Reviewer"
    assert [row["version"] for row in detail["history"]] == [1]
    pickers = (await world.get("/templates")).json()
    assert any(entry["key"] == "bill_of_lading" and entry["version"] == 1 for entry in pickers)

    # Uploads naming the template extract with the published version (the Fake provider's canned answer
    # for the seed document is fitted to the template's schema).
    ext = await world.upload("born-digital", template="bill_of_lading")
    await process(world, app_db, ext, None)
    document = (await world.get(f"/extractions/{ext}")).json()
    assert document["template"] == {"key": "bill_of_lading", "name": "Bill of lading", "version": 1}
    assert document["result"]["data"]["invoice_number"] == "INV-2026-0419"
    assert document["result"]["data"]["carrier"] is None
    assert set(document["result"]["data"]) == {"invoice_number", "carrier", "incoterm", "total", "deposit"}

    # A new draft opens as version 2; the extraction keeps version 1.
    v2 = {**BILL_OF_LADING, "name": "Bill of lading (v2)"}
    reopened = await put(world, "/org/templates/bill_of_lading/draft", json={"definition": v2, "revision": None})
    assert (reopened.json()["draft"]["version"], reopened.json()["draft"]["revision"]) == (2, 1)
    conflict = await put(world, "/org/templates/bill_of_lading/draft", json={"definition": v2, "revision": None})
    assert conflict.status_code == 409  # the editor didn't know about the draft
    await world.post("/org/templates/bill_of_lading/publish", json={"revision": 1})
    detail = (await world.get("/org/templates/bill_of_lading")).json()
    assert (detail["name"], detail["version"], detail["versions"]) == ("Bill of lading (v2)", 2, [2, 1])
    v1 = (await world.get("/org/templates/bill_of_lading/versions/1")).json()
    assert v1["definition"]["name"] == "Bill of lading"
    assert (await world.get("/org/templates/bill_of_lading/versions/9")).status_code == 404
    async with admin_db.sessionmaker() as session:
        extraction = await session.get(Extraction, decode_public_id("ext", ext))
        assert extraction is not None
        version = await session.get(TemplateVersion, extraction.template_version_id)
        assert version is not None
        assert (version.version, version.status) == (1, "published")

    assert await audit_actions(admin_db, world) == ["template.created", "template.published", "template.published"]


async def test_create_validates_keys_and_sources(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    await create(world, "bill_of_lading", definition=BILL_OF_LADING)
    for body, status, code in (
        ({"key": "bill_of_lading", "definition": BILL_OF_LADING}, 409, "template_key_taken"),
        ({"key": "auto", "definition": BILL_OF_LADING}, 400, "invalid_request"),
        ({"key": "none", "definition": BILL_OF_LADING}, 400, "invalid_request"),
        ({"key": "Bad-Key", "definition": BILL_OF_LADING}, 400, "invalid_request"),
        ({"key": "both", "definition": BILL_OF_LADING, "copy_of": {"key": "invoice", "built_in": True}}, 400, None),
        ({"key": "neither"}, 400, "invalid_request"),
        ({"key": "ghost", "copy_of": {"key": "nope", "built_in": True}}, 404, "template_not_found"),
        ({"key": "unpublished", "copy_of": {"key": "bill_of_lading"}}, 404, "template_not_found"),
        ({"key": "broken", "definition": {"name": "x"}}, 400, "invalid_template"),
    ):
        response = await world.post("/org/templates", json=body)
        assert response.status_code == status, (body, response.text)
        if code:
            assert response.json()["error"]["code"] == code


async def test_compile_preview(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.REVIEWER)
    valid = (await world.post("/org/templates/compile", json={"definition": BILL_OF_LADING})).json()
    assert valid["valid"] is True
    assert valid["field_count"] == 5
    assert valid["schema"]["required"] == ["invoice_number", "carrier", "incoterm", "total", "deposit"]
    broken = {
        **BILL_OF_LADING,
        "fields": [*BILL_OF_LADING["fields"], {"key": "kind", "type": "enum"}],
        "rules": [
            {"id": "sum", "type": "add_equals", "operands": ["total", "nope"], "target": "total"},
            {"id": "back", "type": "regex", "field": "carrier", "pattern": "(a)\\1"},
            {"id": "bad", "type": "range", "field": "total", "min": 5, "max": 1},
        ],
    }
    result = (await world.post("/org/templates/compile", json={"definition": broken})).json()
    assert result["valid"] is False
    assert result["schema"] is None
    problems = {problem["path"]: problem["message"] for problem in result["problems"]}
    assert "`values` is required" in problems["fields[5]"]
    assert "RE2" in problems["rules[1].pattern"]
    assert "greater than" in problems["rules[2]"]
    # Rule references are checked once the rest of the definition is valid.
    unknown = {**BILL_OF_LADING, "rules": [{"id": "sum", "type": "add_equals", "operands": ["x"], "target": "total"}]}
    result = (await world.post("/org/templates/compile", json={"definition": unknown})).json()
    assert result["problems"] == [{"path": "", "message": "rule sum: no field 'x'"}]
    # Decimals sent as JSON numbers keep the digits they were written with.
    numeric = {**BILL_OF_LADING, "rules": [{"id": "r", "type": "range", "field": "total", "min": 0.1, "max": 99.99}]}
    assert (await world.post("/org/templates/compile", json={"definition": numeric})).json()["valid"] is True


# ---- duplicate, replace, archive, discard -------------------------------------------------------------


async def test_duplicate_a_builtin_and_replace_it(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    world = await make_world(make_client, admin_db)
    copy = await create(world, "invoice", copy_of={"key": "invoice", "built_in": True}, name="Our invoice")
    assert copy["draft"]["definition"]["name"] == "Our invoice"
    assert copy["draft"]["definition"]["fields"][0]["key"] == "invoice_number"
    assert copy["replaces_built_in"] is True
    # A draft alone doesn't take the key over: uploads still use the built-in.
    library = (await world.get("/org/templates")).json()
    assert by_key(library, "invoice", built_in=True)["replaced"] is False
    assert by_key(library, "invoice", built_in=True)["is_org_default"] is True
    revision = copy["draft"]["revision"]
    assert (await world.post("/org/templates/invoice/publish", json={"revision": revision})).status_code == 200

    library = (await world.get("/org/templates")).json()
    builtin = by_key(library, "invoice", built_in=True)
    ours = by_key(library, "invoice")
    assert (builtin["replaced"], builtin["is_org_default"], builtin["classify_candidate"]) == (True, False, False)
    assert (ours["is_org_default"], ours["classify_candidate"], ours["name"]) == (True, True, "Our invoice")
    pickers = {entry["key"]: entry for entry in (await world.get("/templates")).json()}
    assert pickers["invoice"]["built_in"] is False
    ext = await world.upload("born-digital", template="invoice")
    await process(world, app_db, ext, None)
    assert (await world.get(f"/extractions/{ext}")).json()["template"]["name"] == "Our invoice"

    # Archiving gives the key back to the built-in (it stays the default); restoring takes it again.
    archived = await world.post("/org/templates/invoice/archive")
    assert archived.status_code == 200, archived.text
    assert archived.json()["archived"] is True
    assert (await world.get("/templates")).json()[1]["built_in"] is True
    assert "invoice" not in [e["key"] for e in (await world.get("/org/templates")).json() if not e["built_in"]]
    everything = (await world.get("/org/templates", params={"include_archived": "true"})).json()
    assert by_key(everything, "invoice")["archived"] is True
    read_only = await put(world, "/org/templates/invoice/draft", json={"definition": BILL_OF_LADING, "revision": None})
    assert read_only.status_code == 400
    assert read_only.json()["error"]["code"] == "template_archived"
    restored = await world.post("/org/templates/invoice/restore")
    assert restored.json()["archived"] is False
    assert by_key((await world.get("/org/templates")).json(), "invoice", built_in=True)["replaced"] is True

    # Duplicating an org template copies its latest published version.
    second = await create(world, "invoice_eu", copy_of={"key": "invoice"})
    assert second["draft"]["definition"]["name"] == "Our invoice"


async def test_the_default_template_cant_be_archived(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role=Role.ADMIN)
    created = await create(world, "bill_of_lading", definition=BILL_OF_LADING)
    await world.post("/org/templates/bill_of_lading/publish", json={"revision": created["draft"]["revision"]})
    made_default = await world.client.patch(
        f"{API}/org/settings", json={"processing": {"default_template": "bill_of_lading"}}, headers=world.headers
    )
    assert made_default.status_code == 200
    assert by_key((await world.get("/org/templates")).json(), "bill_of_lading")["is_org_default"] is True
    refused = await world.post("/org/templates/bill_of_lading/archive")
    assert refused.status_code == 400
    assert "default" in refused.json()["error"]["message"]


async def test_discard_a_draft(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    created = await create(world, "bill_of_lading", definition=BILL_OF_LADING)
    never_published = await delete(world, "/org/templates/bill_of_lading/draft", params={"revision": 1})
    assert never_published.status_code == 400
    await world.post("/org/templates/bill_of_lading/publish", json={"revision": created["draft"]["revision"]})
    await put(world, "/org/templates/bill_of_lading/draft", json={"definition": BILL_OF_LADING, "revision": None})
    assert (await delete(world, "/org/templates/bill_of_lading/draft", params={"revision": 7})).status_code == 409
    discarded = await delete(world, "/org/templates/bill_of_lading/draft", params={"revision": 1})
    assert discarded.status_code == 200, discarded.text
    assert (discarded.json()["draft"], discarded.json()["version"]) == (None, 1)
    # The next draft reuses the discarded number.
    reopened = await put(
        world, "/org/templates/bill_of_lading/draft", json={"definition": BILL_OF_LADING, "revision": None}
    )
    assert reopened.json()["draft"]["version"] == 2
    assert "template.draft_discarded" in await audit_actions(admin_db, world)


# ---- permissions and isolation -----------------------------------------------------------------------


async def test_reviewers_read_and_developers_build(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db)
    created = await create(world, "bill_of_lading", definition=BILL_OF_LADING)
    reviewer = await join(world, make_client, admin_db, Role.REVIEWER)
    assert (await reviewer.get("/org/templates")).status_code == 200
    assert (await reviewer.get("/org/templates/bill_of_lading")).json()["draft"]["revision"] == 1
    for method, path, body in (
        ("POST", "/org/templates", {"key": "x", "definition": BILL_OF_LADING}),
        ("PUT", "/org/templates/bill_of_lading/draft", {"definition": BILL_OF_LADING, "revision": 1}),
        ("POST", "/org/templates/bill_of_lading/publish", {"revision": 1}),
        ("POST", "/org/templates/bill_of_lading/archive", {}),
        ("POST", "/org/templates/bill_of_lading/tests", {"document": "ext_x", "definition": BILL_OF_LADING}),
    ):
        response = await reviewer.client.request(method, f"{API}{path}", json=body, headers=reviewer.headers)
        assert response.status_code == 403, (method, path, response.text)
    assert created["draft"]["revision"] == 1


async def test_other_organizations_see_nothing(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    ours = await make_world(make_client, admin_db)
    created = await create(ours, "bill_of_lading", definition=BILL_OF_LADING)
    await ours.post("/org/templates/bill_of_lading/publish", json={"revision": created["draft"]["revision"]})
    theirs = await make_world(make_client, admin_db)
    assert [entry["key"] for entry in (await theirs.get("/org/templates")).json()] == BUILT_INS
    assert (await theirs.get("/org/templates/bill_of_lading")).status_code == 404
    assert (await theirs.post("/org/templates/bill_of_lading/archive")).status_code == 404
    copy = await theirs.post("/org/templates", json={"key": "stolen", "copy_of": {"key": "bill_of_lading"}})
    assert copy.status_code == 404
    # The same key is free in another organization.
    await create(theirs, "bill_of_lading", definition=BILL_OF_LADING)
    # RLS: an unscoped query in their tenant sees only their template.
    async with tenant_session(app_db, theirs.org.id) as session:
        rows = (
            await session.execute(select(Template.organization_id).where(Template.key == "bill_of_lading"))
        ).scalars()
        assert list(rows) == [theirs.org.id]


def test_problems_name_their_place_in_plain_words() -> None:
    _, problems = authoring.parse_definition(
        {
            "name": "x",
            "document_type": "x",
            "fields": [{"key": "PO Ref", "type": "string"}, {"key": "total", "type": "money"}],
            "rules": [{"id": "r", "type": "range", "field": "Total amount", "min": 0.1}],
        }
    )
    assert [(problem.path, problem.message) for problem in problems] == [
        ("fields[0].key", "Use lower-case letters, digits and _, starting with a letter (at most 64 characters)."),
        ("rules[0].field", "Name a field by its key, with dots into groups (vendor.name)."),
    ]
