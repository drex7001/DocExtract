"""`/v1/templates` (ARCHITECTURE.md §9): the templates an organization can extract with — its own and
the built-ins — with the compiled portable schema."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from starlette.responses import Response

from docextract.auth.api_keys import ApiKeyContext, require_scope
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.errors import APIError
from docextract.extractions.schemas import TemplateDetail, TemplateList, error_responses
from docextract.responses import DecimalJSONResponse
from docextract.templates.service import ResolvedTemplate, list_templates, resolve_template

router = APIRouter(prefix="/templates", tags=["Templates"])

TemplatesKey = Annotated[ApiKeyContext, Depends(require_scope("templates:read"))]


def _summary(template: ResolvedTemplate) -> dict[str, object]:
    return {
        "key": template.key,
        "name": template.name,
        "document_type": template.document_type,
        "version": template.version,
        "built_in": template.built_in,
    }


@router.get(
    "",
    response_model=TemplateList,
    responses=error_responses(401, 403, 429),
    operation_id="listTemplates",
    summary="List templates",
)
async def get_templates(request: Request, api_key: TemplatesKey) -> Response:
    """Every template the organization can use: its own and the built-ins, latest published versions."""
    db: Database = request.app.state.db
    async with tenant_session(db, api_key.org_id) as session:
        templates = await list_templates(session)
    return DecimalJSONResponse({"data": [_summary(template) for template in templates]})


@router.get(
    "/{key}",
    response_model=TemplateDetail,
    responses=error_responses(401, 403, 404, 429),
    operation_id="getTemplate",
    summary="Get a template",
)
async def get_template(
    key: Annotated[str, Path(max_length=64)],
    request: Request,
    api_key: TemplatesKey,
    version: Annotated[int | None, Query(ge=1, description="A published version; default the latest.")] = None,
) -> Response:
    """The definition and the compiled JSON Schema the extraction output matches."""
    db: Database = request.app.state.db
    async with tenant_session(db, api_key.org_id) as session:
        template = await resolve_template(session, key, version)
    if template is None:
        raise APIError(404, "template_not_found", f"No published template `{key}`.", template=key)
    return DecimalJSONResponse(
        {**_summary(template), "definition": template.definition, "schema": template.compiled_schema}
    )
