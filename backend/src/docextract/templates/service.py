"""Resolving templates for an organization: its own templates plus the built-ins (RLS shows both;
a published org template shadows a built-in with the same key). Call inside a tenant-scoped session.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.orgs.models import Organization
from docextract.templates.definition import TemplateDefinition
from docextract.templates.models import Template, TemplateTest, TemplateVersion

AUTO = "auto"


@dataclass(frozen=True)
class ResolvedTemplate:
    template_id: uuid.UUID
    version_id: uuid.UUID
    key: str
    name: str
    document_type: str
    version: int
    built_in: bool
    definition: dict[str, Any]
    compiled_schema: dict[str, Any]

    def parsed(self) -> TemplateDefinition:
        return TemplateDefinition.model_validate(self.definition)


async def find_template(session: AsyncSession, key: str) -> Template | None:
    """The template `key` resolves to: the organization's own when it has a published version (a draft
    alone doesn't replace a built-in yet), else the built-in."""
    has_published = (
        select(TemplateVersion.id)
        .where(TemplateVersion.template_id == Template.id, TemplateVersion.status == "published")
        .exists()
    )
    return (
        await session.execute(
            select(Template)
            .where(Template.key == key, Template.archived_at.is_(None), has_published)
            .order_by(Template.organization_id.is_(None))  # the org's own first (False sorts before True)
            .limit(1)
        )
    ).scalar_one_or_none()


def _resolved(template: Template, version: TemplateVersion) -> ResolvedTemplate:
    return ResolvedTemplate(
        template_id=template.id,
        version_id=version.id,
        key=template.key,
        name=template.name,
        document_type=template.document_type,
        version=version.version,
        built_in=template.organization_id is None,
        definition=version.definition,
        compiled_schema=version.compiled_schema,
    )


async def resolve_template(session: AsyncSession, key: str, version: int | None = None) -> ResolvedTemplate | None:
    """The latest published version of `key`, or exactly `version` when pinned; None if either is
    unknown to this organization."""
    template = await find_template(session, key)
    if template is None:
        return None
    query = select(TemplateVersion).where(
        TemplateVersion.template_id == template.id, TemplateVersion.status == "published"
    )
    if version is not None:
        query = query.where(TemplateVersion.version == version)
    found = (await session.execute(query.order_by(TemplateVersion.version.desc()).limit(1))).scalar_one_or_none()
    return _resolved(template, found) if found is not None else None


async def version_by_id(session: AsyncSession, version_id: uuid.UUID) -> ResolvedTemplate | None:
    row = (
        await session.execute(
            select(Template, TemplateVersion)
            .join(TemplateVersion, TemplateVersion.template_id == Template.id)
            .where(TemplateVersion.id == version_id)
        )
    ).one_or_none()
    return _resolved(row[0], row[1]) if row is not None else None


async def default_template_key(session: AsyncSession, org_id: uuid.UUID) -> str:
    """The org's processing setting `default_template`, else the built-in default (D-026)."""
    settings: dict[str, Any] = (
        await session.execute(select(Organization.settings).where(Organization.id == org_id))
    ).scalar_one_or_none() or {}
    processing = settings.get("processing")
    configured = processing.get("default_template") if isinstance(processing, dict) else None
    if isinstance(configured, str) and configured:
        return configured
    return await builtin_default_key(session) or AUTO


async def builtin_default_key(session: AsyncSession) -> str | None:
    """The platform default template (the built-in marked default, D-026)."""
    found: str | None = (
        await session.execute(
            select(Template.key).where(
                Template.organization_id.is_(None), Template.is_default.is_(True), Template.archived_at.is_(None)
            )
        )
    ).scalar_one_or_none()
    return found


async def list_templates(session: AsyncSession) -> list[ResolvedTemplate]:
    """Every template the org can use (latest published version each), shadowed built-ins hidden."""
    rows = (
        await session.execute(
            select(Template, TemplateVersion)
            .join(TemplateVersion, TemplateVersion.template_id == Template.id)
            .where(Template.archived_at.is_(None), TemplateVersion.status == "published")
            .order_by(Template.key, Template.organization_id.is_(None), TemplateVersion.version.desc())
        )
    ).all()
    latest: dict[str, ResolvedTemplate] = {}
    for template, version in rows:
        latest.setdefault(template.key, _resolved(template, version))
    return list(latest.values())


async def purge_sample_tests(session: AsyncSession, extraction_id: uuid.UUID, now: datetime) -> None:
    """The document was deleted or purged: so is what template test runs extracted from it (D-035)."""
    await session.execute(
        update(TemplateTest)
        .where(TemplateTest.extraction_id == extraction_id, TemplateTest.purged_at.is_(None))
        .values(data=None, validation=None, purged_at=now)
    )
