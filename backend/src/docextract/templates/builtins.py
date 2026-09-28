"""Built-in templates: `templates/builtin/<key>.json` upserted by `docextract migrate` (§11).

Built-ins have no organization (`organization_id IS NULL`), so only the admin role writes them. A
file whose canonical definition differs from the latest published version becomes a new published
version — existing extractions keep pointing at the exact version they used. A built-in whose
file was removed is archived, never deleted. The invoice template is the platform default (D-026).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock, jsonutil
from docextract.db.engine import Database
from docextract.ids import uuid7
from docextract.templates.compiler import compile_schema
from docextract.templates.definition import TemplateDefinition
from docextract.templates.models import Template, TemplateVersion

DEFAULT_BUILTIN_KEY = "invoice"


@dataclass
class SyncReport:
    created: list[str] = field(default_factory=list)
    new_versions: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)


def canonical_definition(definition: TemplateDefinition) -> dict[str, Any]:
    """The stored form: every default spelled out, Decimals kept as numbers."""
    stored: dict[str, Any] = definition.model_dump(mode="python", exclude_none=True)
    return stored


def load_builtin_files(templates_dir: Path) -> dict[str, TemplateDefinition]:
    definitions = {}
    for path in sorted((templates_dir / "builtin").glob("*.json")):
        try:
            definitions[path.stem] = TemplateDefinition.model_validate(jsonutil.loads(path.read_bytes()))
        except ValueError as exc:
            raise ValueError(f"built-in template {path.name} is invalid: {exc}") from exc
    return definitions


async def _sync_one(session: AsyncSession, key: str, definition: TemplateDefinition, report: SyncReport) -> None:
    now = clock.utcnow()
    template = (
        await session.execute(select(Template).where(Template.organization_id.is_(None), Template.key == key))
    ).scalar_one_or_none()
    if template is None:
        template = Template(
            id=uuid7(),
            organization_id=None,
            key=key,
            name=definition.name,
            document_type=definition.document_type,
            is_default=key == DEFAULT_BUILTIN_KEY,
            created_at=now,
        )
        session.add(template)
        await session.flush()
        report.created.append(key)
    else:
        template.name = definition.name
        template.document_type = definition.document_type
        template.is_default = key == DEFAULT_BUILTIN_KEY
        template.archived_at = None

    canonical = canonical_definition(definition)
    latest = (
        await session.execute(
            select(TemplateVersion)
            .where(TemplateVersion.template_id == template.id, TemplateVersion.status == "published")
            .order_by(TemplateVersion.version.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is not None and latest.definition == canonical:
        if key not in report.created:
            report.unchanged.append(key)
        return
    highest = (
        await session.execute(
            select(func.max(TemplateVersion.version)).where(TemplateVersion.template_id == template.id)
        )
    ).scalar_one()
    session.add(
        TemplateVersion(
            id=uuid7(),
            template_id=template.id,
            organization_id=None,
            version=(highest or 0) + 1,
            definition=canonical,
            compiled_schema=compile_schema(definition),
            status="published",
            published_at=now,
            created_at=now,
        )
    )
    if key not in report.created:
        report.new_versions.append(key)


async def sync_builtin_templates(admin_db: Database, templates_dir: Path) -> SyncReport:
    """Upsert every built-in in one admin transaction (idempotent)."""
    definitions = load_builtin_files(templates_dir)
    report = SyncReport()
    async with admin_db.sessionmaker() as session, session.begin():
        for key, definition in definitions.items():
            await _sync_one(session, key, definition, report)
        stale = (
            await session.execute(
                update(Template)
                .where(
                    Template.organization_id.is_(None),
                    Template.key.not_in(list(definitions) or [""]),
                    Template.archived_at.is_(None),
                )
                .values(archived_at=clock.utcnow(), is_default=False)
                .returning(Template.key)
            )
        ).scalars()
        report.archived.extend(stale)
    return report
