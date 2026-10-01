"""Template authoring (ARCHITECTURE.md §11, Appendix B.5; M7): an organization's templates are edited as a
draft and published as immutable versions. Call inside the organization's tenant session.

- A template starts with a first draft: a definition from the builder, or a copy of a built-in or of
  another template ("duplicate to customize", §11). Built-ins themselves are read-only.
- The draft is the builder's working copy — one per template, numbered one above the highest version —
  saved whole with the `revision` the editor started from; a stale revision is a 409 `draft_conflict`, so
  two editors never silently overwrite each other. Drafts are always valid definitions, compiled when
  saved, so the schema preview is the real one.
- Publishing turns the draft into the next immutable version. Extractions keep the exact version they ran
  with and `/v1` clients may pin one; the template's name and document type follow the latest version.
- Templates are archived, never deleted (extractions reference their versions). An archived template is
  read-only and invisible to uploads and pickers until restored; the organization's default template
  can't be archived (unless a built-in with its key takes over).
- An organization template whose key is a built-in's replaces that built-in for the organization once it
  is published: the organization's own template wins when a key is resolved (`service.find_template`).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.errors import APIError
from docextract.ids import uuid7
from docextract.templates.builtins import canonical_definition
from docextract.templates.compiler import compile_schema
from docextract.templates.definition import TemplateDefinition, iter_fields
from docextract.templates.models import Template, TemplateVersion
from docextract.templates.service import AUTO

# `auto` asks for classification; `none` is the classifier's "no template" answer.
RESERVED_KEYS = frozenset({AUTO, "none"})
MAX_TEMPLATES = 200  # per organization, archived ones included


@dataclass(frozen=True)
class Problem:
    """Why a definition is invalid: `path` into the definition (`fields[2].values`, `rules[0].target`;
    empty for the whole template) and a readable message."""

    path: str
    message: str


def _path(loc: tuple[int | str, ...]) -> str:
    out = ""
    for index, part in enumerate(loc):
        if isinstance(part, int):
            out += f"[{part}]"
        elif loc[0] == "rules" and index == 2:
            continue  # the discriminator tag of the rule union (`rules.0.sum_equals.target`)
        else:
            out += f".{part}" if out else part
    return out


def _decimals(value: Any) -> Any:
    """JSON floats (from a request body) as the Decimals they spell, so `0.02` stays exactly 0.02."""
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, dict):
        return {key: _decimals(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decimals(item) for item in value]
    return value


_KEY_HINT = "Use lower-case letters, digits and _, starting with a letter (at most 64 characters)."
_PATH_HINT = "Name a field by its key, with dots into groups (vendor.name)."


def _message(error: Any) -> str:
    if error["type"] == "string_pattern_mismatch":
        pattern = str(error.get("ctx", {}).get("pattern", ""))
        return _PATH_HINT if "\\." in pattern or "_." in pattern else _KEY_HINT
    return str(error["msg"]).removeprefix("Value error, ")


def parse_definition(raw: Any) -> tuple[TemplateDefinition | None, list[Problem]]:
    """The definition, or the problems that keep it from being one."""
    try:
        return TemplateDefinition.model_validate(_decimals(raw)), []
    except ValidationError as exc:
        problems = [Problem(_path(tuple(error["loc"])), _message(error)) for error in exc.errors(include_url=False)]
        return None, problems


def require_definition(raw: Any) -> TemplateDefinition:
    definition, problems = parse_definition(raw)
    if definition is None:
        first = problems[0]
        where = f"{first.path}: " if first.path else ""
        raise APIError(
            400,
            "invalid_template",
            f"The template is not valid — {where}{first.message}",
            problems=[{"path": problem.path, "message": problem.message} for problem in problems],
        )
    return definition


def field_count(definition: TemplateDefinition) -> int:
    return sum(1 for _ in iter_fields(definition.fields))


# ---- loading -----------------------------------------------------------------------------------------


async def org_template(session: AsyncSession, key: str, *, for_update: bool = False) -> Template:
    """The organization's own template `key` (archived ones included); 404 otherwise."""
    query = select(Template).where(Template.organization_id.is_not(None), Template.key == key)
    if for_update:
        query = query.with_for_update()
    template = (await session.execute(query)).scalar_one_or_none()
    if template is None:
        raise APIError(404, "template_not_found", f"This organization has no template `{key}`.", template=key)
    return template


async def builtin_template(session: AsyncSession, key: str) -> Template:
    template = (
        await session.execute(
            select(Template).where(
                Template.organization_id.is_(None), Template.key == key, Template.archived_at.is_(None)
            )
        )
    ).scalar_one_or_none()
    if template is None:
        raise APIError(404, "template_not_found", f"No built-in template `{key}`.", template=key)
    return template


async def draft_of(
    session: AsyncSession, template_id: uuid.UUID, *, for_update: bool = False
) -> TemplateVersion | None:
    query = select(TemplateVersion).where(TemplateVersion.template_id == template_id, TemplateVersion.status == "draft")
    if for_update:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


async def published_versions(session: AsyncSession, template_id: uuid.UUID) -> list[TemplateVersion]:
    """Newest first."""
    return list(
        (
            await session.execute(
                select(TemplateVersion)
                .where(TemplateVersion.template_id == template_id, TemplateVersion.status == "published")
                .order_by(TemplateVersion.version.desc())
            )
        ).scalars()
    )


async def published_version(session: AsyncSession, template_id: uuid.UUID, version: int | None) -> TemplateVersion:
    query = select(TemplateVersion).where(
        TemplateVersion.template_id == template_id, TemplateVersion.status == "published"
    )
    if version is not None:
        query = query.where(TemplateVersion.version == version)
    found = (await session.execute(query.order_by(TemplateVersion.version.desc()).limit(1))).scalar_one_or_none()
    if found is None:
        raise APIError(404, "template_not_found", "No such published version.", version=version)
    return found


async def _next_version(session: AsyncSession, template_id: uuid.UUID) -> int:
    highest = (
        await session.execute(
            select(func.max(TemplateVersion.version)).where(TemplateVersion.template_id == template_id)
        )
    ).scalar_one()
    return int(highest or 0) + 1


def _require_active(template: Template) -> None:
    if template.archived_at is not None:
        raise APIError(400, "template_archived", "This template is archived. Restore it to change it.")


def _stale(revision: int | None) -> APIError:
    return APIError(
        409,
        "draft_conflict",
        "The draft changed since you opened it (someone else saved, published or discarded it). "
        "Reload to see the latest draft.",
        revision=revision,
    )


# ---- changes -----------------------------------------------------------------------------------------


async def active_count(session: AsyncSession, org_id: uuid.UUID) -> int:
    """The organization's own templates that aren't archived (the plans' `custom_templates` limit)."""
    count: int = (
        await session.execute(
            select(func.count())
            .select_from(Template)
            .where(Template.organization_id == org_id, Template.archived_at.is_(None))
        )
    ).scalar_one()
    return count


async def create(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    key: str,
    definition: TemplateDefinition,
    now: datetime,
) -> Template:
    """A new organization template with `definition` as its first draft (version 1)."""
    if key in RESERVED_KEYS:
        raise APIError(400, "invalid_request", f"`{key}` is reserved. Choose another key.", field="key")
    taken = (
        await session.execute(select(Template.id).where(Template.organization_id == org_id, Template.key == key))
    ).scalar_one_or_none()
    if taken is not None:
        raise APIError(409, "template_key_taken", f"The organization already has a template `{key}`.", field="key")
    count = (
        await session.execute(select(func.count()).select_from(Template).where(Template.organization_id == org_id))
    ).scalar_one()
    if count >= MAX_TEMPLATES:
        raise APIError(400, "invalid_request", f"An organization can have at most {MAX_TEMPLATES} templates.")
    template = Template(
        id=uuid7(),
        organization_id=org_id,
        key=key,
        name=definition.name,
        document_type=definition.document_type,
        is_default=False,
        created_at=now,
    )
    session.add(template)
    await session.flush()
    session.add(_draft_row(template, 1, definition, user_id=user_id, now=now))
    await session.flush()
    return template


def _draft_row(
    template: Template, version: int, definition: TemplateDefinition, *, user_id: uuid.UUID, now: datetime
) -> TemplateVersion:
    return TemplateVersion(
        id=uuid7(),
        template_id=template.id,
        organization_id=template.organization_id,
        version=version,
        definition=canonical_definition(definition),
        compiled_schema=compile_schema(definition),
        status="draft",
        created_by=user_id,
        revision=1,
        updated_at=now,
        created_at=now,
    )


async def save_draft(
    session: AsyncSession,
    template: Template,
    *,
    definition: TemplateDefinition,
    revision: int | None,
    user_id: uuid.UUID,
    now: datetime,
) -> TemplateVersion:
    """Replace the draft with `definition`. `revision` is the draft revision the editor started from, or
    null when there was no draft (a new one is opened)."""
    _require_active(template)
    draft = await draft_of(session, template.id, for_update=True)
    if draft is None:
        if revision is not None:
            raise _stale(revision)
        draft = _draft_row(template, await _next_version(session, template.id), definition, user_id=user_id, now=now)
        session.add(draft)
        await session.flush()
        return draft
    if revision != draft.revision:
        raise _stale(revision)
    draft.definition = canonical_definition(definition)
    draft.compiled_schema = compile_schema(definition)
    draft.revision += 1
    draft.updated_at = now
    await session.flush()
    return draft


async def discard_draft(session: AsyncSession, template: Template, *, revision: int) -> int:
    """Delete the draft; returns the discarded version number."""
    _require_active(template)
    draft = await draft_of(session, template.id, for_update=True)
    if draft is None or draft.revision != revision:
        raise _stale(revision)
    if not await published_versions(session, template.id):
        raise APIError(
            400, "invalid_request", "This template has never been published: archive it instead of discarding."
        )
    version = draft.version
    await session.delete(draft)
    await session.flush()
    return version


async def publish(
    session: AsyncSession, template: Template, *, revision: int, user_id: uuid.UUID, now: datetime
) -> TemplateVersion:
    """The draft becomes the next immutable published version."""
    _require_active(template)
    draft = await draft_of(session, template.id, for_update=True)
    if draft is None or draft.revision != revision:
        raise _stale(revision)
    definition = TemplateDefinition.model_validate(draft.definition)
    draft.status = "published"
    draft.published_at = now
    draft.published_by = user_id
    template.name = definition.name
    template.document_type = definition.document_type
    await session.flush()
    return draft


async def archive(session: AsyncSession, template: Template, *, default_key: str, now: datetime) -> None:
    """Archive the template; uploads naming its key fall back to a built-in with that key, if any."""
    if template.archived_at is not None:
        return
    if template.key == default_key:
        builtin = (
            await session.execute(
                select(Template.id).where(
                    Template.organization_id.is_(None), Template.key == template.key, Template.archived_at.is_(None)
                )
            )
        ).scalar_one_or_none()
        if builtin is None:
            raise APIError(
                400,
                "invalid_request",
                "This is the organization's default template. Choose another default before archiving it.",
            )
    template.archived_at = now
    await session.flush()


async def restore(session: AsyncSession, template: Template) -> None:
    template.archived_at = None
    await session.flush()


# ---- the library -------------------------------------------------------------------------------------


@dataclass
class LibraryEntry:
    template: Template
    published: TemplateVersion | None  # the latest
    draft: TemplateVersion | None
    versions: list[int] = field(default_factory=list)  # published, newest first

    @property
    def built_in(self) -> bool:
        return self.template.organization_id is None

    def definition(self) -> TemplateDefinition:
        current = self.draft if self.published is None else self.published
        assert current is not None
        return TemplateDefinition.model_validate(current.definition)

    @property
    def updated_at(self) -> datetime | None:
        moments = [
            moment
            for moment in (
                self.draft.updated_at if self.draft else None,
                self.published.published_at if self.published else None,
            )
            if moment is not None
        ]
        return max(moments) if moments else None


async def library(session: AsyncSession, *, include_archived: bool) -> list[LibraryEntry]:
    """The organization's templates and the built-ins (RLS shows both), with their latest published
    version and draft. Archived built-ins are never listed."""
    query = select(Template)
    if include_archived:
        query = query.where(Template.archived_at.is_(None) | Template.organization_id.is_not(None))
    else:
        query = query.where(Template.archived_at.is_(None))
    templates = list(
        (await session.execute(query.order_by(Template.organization_id.is_(None), Template.key))).scalars()
    )
    ids = [template.id for template in templates]
    if not ids:
        return []
    published = (TemplateVersion.template_id.in_(ids)) & (TemplateVersion.status == "published")
    numbers: dict[uuid.UUID, list[int]] = {
        row[0]: list(row[1])
        for row in await session.execute(
            select(
                TemplateVersion.template_id,
                func.array_agg(aggregate_order_by(TemplateVersion.version, TemplateVersion.version.desc())),
            )
            .where(published)
            .group_by(TemplateVersion.template_id)
        )
    }
    newest = (
        select(TemplateVersion.template_id, func.max(TemplateVersion.version))
        .where(published)
        .group_by(TemplateVersion.template_id)
    )
    latest = {
        row.template_id: row
        for row in (
            await session.execute(
                select(TemplateVersion).where(tuple_(TemplateVersion.template_id, TemplateVersion.version).in_(newest))
            )
        ).scalars()
    }
    drafts = {
        row.template_id: row
        for row in (
            await session.execute(
                select(TemplateVersion).where(TemplateVersion.template_id.in_(ids), TemplateVersion.status == "draft")
            )
        ).scalars()
    }
    return [
        LibraryEntry(template, latest.get(template.id), drafts.get(template.id), numbers.get(template.id, []))
        for template in templates
        if template.id in latest or template.id in drafts
    ]
