"""Templates for the dashboard (`/api/internal/templates`, `templates:read`): the pickers of the upload
playground, re-run and processing settings, and the definition the review form is generated from. Read
only — the builder, drafts and publishing arrive with the templates UI (M7)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from docextract.auth.deps import OrgContext, require_permission
from docextract.auth.permissions import Permission
from docextract.errors import APIError
from docextract.extractions.wire import to_wire
from docextract.templates.definition import TemplateDefinition
from docextract.templates.models import TemplateVersion
from docextract.templates.service import default_template_key, list_templates, resolve_template

router = APIRouter(prefix="/templates", tags=["templates"])

Reader = Annotated[OrgContext, Depends(require_permission(Permission.TEMPLATES_READ))]


class TemplateSummaryOut(BaseModel):
    key: str
    name: str
    document_type: str
    version: int = Field(description="The latest published version.")
    versions: list[int] = Field(description="Every published version, newest first.")
    built_in: bool
    is_org_default: bool = Field(description="Uploads without a template use it (processing settings).")


class TemplateDefinitionOut(BaseModel):
    key: str
    name: str
    document_type: str
    version: int
    built_in: bool
    definition: TemplateDefinition = Field(description="Appendix B definition; decimals as strings (D-017).")
    schema_: dict[str, Any] = Field(alias="schema", description="The compiled portable JSON Schema.")


@router.get("", operation_id="listOrgTemplates")
async def list_org_templates(org: Reader) -> list[TemplateSummaryOut]:
    async with org.session() as session:
        templates = await list_templates(session)
        default_key = await default_template_key(session, org.org_id)
        rows = (
            await session.execute(
                select(TemplateVersion.template_id, TemplateVersion.version)
                .where(
                    TemplateVersion.template_id.in_([template.template_id for template in templates]),
                    TemplateVersion.status == "published",
                )
                .order_by(TemplateVersion.version.desc())
            )
        ).all()
    versions: dict[uuid.UUID, list[int]] = {}
    for row in rows:
        versions.setdefault(row.template_id, []).append(row.version)
    return [
        TemplateSummaryOut(
            key=template.key,
            name=template.name,
            document_type=template.document_type,
            version=template.version,
            versions=versions.get(template.template_id, [template.version]),
            built_in=template.built_in,
            is_org_default=template.key == default_key,
        )
        for template in templates
    ]


@router.get("/{key}", operation_id="getOrgTemplate", response_model_by_alias=True)
async def get_org_template(
    key: str,
    org: Reader,
    version: Annotated[int | None, Query(ge=1, description="A published version; default the latest.")] = None,
) -> TemplateDefinitionOut:
    async with org.session() as session:
        template = await resolve_template(session, key, version)
    if template is None:
        raise APIError(404, "template_not_found", f"No published template `{key}`.", template=key)
    return TemplateDefinitionOut(
        key=template.key,
        name=template.name,
        document_type=template.document_type,
        version=template.version,
        built_in=template.built_in,
        definition=template.parsed(),
        schema=to_wire(None, template.compiled_schema),
    )
