"""The templates builder's API (`/api/internal/org/templates`; Appendix D → Templates; M7): the library of
the organization's templates and the built-in gallery, create / duplicate, the draft (save, discard,
publish), version history, archive / restore, a compile preview (problems + portable schema) and test runs
on sample documents (D-035). Reading needs `templates:read`, changing and testing `templates:manage`; every
change is audited (draft saves are not — publishing is).

Definitions travel as Appendix B JSON with decimals as strings (D-017, D-034); numbers are accepted too.
An invalid definition is a 400 `invalid_template` whose `problems` list every issue with its path.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.api.limits import enforce_org_limits
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip, require_permission
from docextract.auth.permissions import Permission
from docextract.billing.entitlements import entitlements
from docextract.errors import APIError
from docextract.extractions.dashboard import ValidationOut
from docextract.extractions.models import Extraction
from docextract.extractions.wire import to_wire
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id
from docextract.orgs.models import Organization
from docextract.orgs.service import member_names
from docextract.pipeline.engine import ProcessingOptions
from docextract.templates import authoring, testing
from docextract.templates.compiler import compile_schema
from docextract.templates.definition import TemplateDefinition
from docextract.templates.models import TemplateTest
from docextract.templates.service import default_template_key

router = APIRouter(prefix="/org/templates", tags=["templates"])

Reader = Annotated[OrgContext, Depends(require_permission(Permission.TEMPLATES_READ))]
Manager = Annotated[OrgContext, Depends(require_permission(Permission.TEMPLATES_MANAGE))]
Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$", description="Lower-case letters, digits, `_`.")]
BuiltInQuery = Annotated[bool, Query(description="The built-in with this key (the gallery), not the org's own.")]
TemplateTestStatus = Literal["queued", "processing", "completed", "needs_review", "failed"]
RECENT_TESTS = 10


# ---- models ------------------------------------------------------------------------------------------


class TemplateProblem(BaseModel):
    path: str = Field(description="Where in the definition (`fields[2].values`, `rules[0].target`); empty: overall.")
    message: str


class LibraryTemplate(BaseModel):
    key: str
    name: str
    document_type: str
    description: str | None
    built_in: bool
    version: int | None = Field(description="The latest published version; null until the first publish.")
    versions: list[int] = Field(description="Published versions, newest first.")
    has_draft: bool
    draft_updated_at: datetime | None
    archived: bool
    field_count: int
    is_org_default: bool = Field(description="Uploads that name no template use it (processing settings).")
    classify_candidate: bool = Field(description="Auto-classification may pick it (processing settings).")
    replaces_built_in: bool = Field(description="An org template with a built-in's key: it wins for that key.")
    replaced: bool = Field(description="A built-in the organization replaced with its own template.")
    updated_at: datetime | None


class TemplateDraft(BaseModel):
    version: int = Field(description="The version number publishing will create.")
    revision: int = Field(description="Send it back with the next save, publish or discard (409 when stale).")
    updated_at: datetime | None
    updated_by: str | None
    definition: TemplateDefinition
    json_schema: dict[str, Any] = Field(alias="schema", description="The compiled portable schema.")


class PublishedTemplateVersion(BaseModel):
    version: int
    published_at: datetime | None
    published_by: str | None
    definition: TemplateDefinition
    json_schema: dict[str, Any] = Field(alias="schema")


class TemplateVersionOut(BaseModel):
    version: int
    published_at: datetime | None
    published_by: str | None


class LibraryTemplateDetail(LibraryTemplate):
    published: PublishedTemplateVersion | None = Field(description="The latest published version.")
    draft: TemplateDraft | None
    history: list[TemplateVersionOut] = Field(description="Every published version, newest first.")


class TemplateCopySource(BaseModel):
    key: str = Field(max_length=64)
    built_in: bool = Field(default=False, description="Copy the built-in, even if the org replaced it.")
    version: int | None = Field(default=None, ge=1, description="A published version; default the latest.")


class TemplateCreateIn(BaseModel):
    key: Key
    name: str | None = Field(default=None, min_length=1, max_length=200, description="Overrides the copy's name.")
    definition: dict[str, Any] | None = Field(default=None, description="The first draft (Appendix B).")
    copy_of: TemplateCopySource | None = Field(default=None, description="Start from a built-in or another template.")


class TemplateDraftIn(BaseModel):
    definition: dict[str, Any]
    revision: int | None = Field(description="The draft revision you edited; null when there was no draft.")


class TemplateRevisionIn(BaseModel):
    revision: int


class TemplateCompileIn(BaseModel):
    definition: dict[str, Any]


class TemplateCompileResult(BaseModel):
    valid: bool
    problems: list[TemplateProblem]
    json_schema: dict[str, Any] | None = Field(alias="schema", description="The portable schema when valid.")
    field_count: int | None


class TemplateTestIn(BaseModel):
    document: str = Field(description="The sample: an `ext_…` document of the organization.")
    definition: dict[str, Any] = Field(description="The definition to test — usually the builder's unsaved state.")


class TemplateTestDocument(BaseModel):
    id: str
    file_name: str | None
    pages: int | None


class TemplateTestError(BaseModel):
    code: str
    message: str


class TemplateTestRun(BaseModel):
    id: str
    status: TemplateTestStatus
    document: TemplateTestDocument
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    created_by: str | None
    pages: int
    billed_pages: int
    input_route: str | None
    provider: str | None
    model: str | None
    fallback_depth: int | None
    escalated: bool
    review_reasons: list[str]
    data: dict[str, Any] | None = Field(description="The extracted data; numbers as decimal strings (D-017).")
    validation: ValidationOut | None
    definition: TemplateDefinition | None = Field(description="The definition that ran.")
    error: TemplateTestError | None
    purged: bool = Field(description="The result is no longer kept (after 24 h, or the sample was deleted).")


# ---- helpers -----------------------------------------------------------------------------------------


async def _org_state(session: AsyncSession, org_id: uuid.UUID) -> tuple[str, ProcessingOptions]:
    settings = (await session.execute(select(Organization.settings).where(Organization.id == org_id))).scalar()
    return await default_template_key(session, org_id), ProcessingOptions.from_settings(settings)


def _replacing_keys(entries: list[authoring.LibraryEntry]) -> set[str]:
    """Keys the organization's own templates take over: active and published (`service.find_template`)."""
    return {
        entry.template.key
        for entry in entries
        if not entry.built_in and entry.template.archived_at is None and entry.published is not None
    }


def _summary(
    entry: authoring.LibraryEntry,
    *,
    default_key: str,
    options: ProcessingOptions,
    builtin_keys: set[str],
    org_keys: set[str],
) -> LibraryTemplate:
    template = entry.template
    definition = entry.definition()
    archived = template.archived_at is not None
    published = entry.published is not None
    active = not archived and published and (not entry.built_in or template.key not in org_keys)
    return LibraryTemplate(
        key=template.key,
        name=template.name,
        document_type=template.document_type,
        description=definition.description,
        built_in=entry.built_in,
        version=entry.published.version if entry.published else None,
        versions=entry.versions,
        has_draft=entry.draft is not None,
        draft_updated_at=entry.draft.updated_at if entry.draft else None,
        archived=archived,
        field_count=authoring.field_count(definition),
        is_org_default=active and template.key == default_key,
        classify_candidate=active and options.classifies(template.key),
        replaces_built_in=not entry.built_in and template.key in builtin_keys,
        replaced=entry.built_in and template.key in org_keys,
        updated_at=entry.updated_at,
    )


async def _detail(session: AsyncSession, org: OrgContext, key: str, *, built_in: bool) -> LibraryTemplateDetail:
    entries = await authoring.library(session, include_archived=True)
    entry = next((e for e in entries if e.template.key == key and e.built_in == built_in), None)
    if entry is None:
        raise APIError(404, "template_not_found", f"No template `{key}`.", template=key)
    default_key, options = await _org_state(session, org.org_id)
    summary = _summary(
        entry,
        default_key=default_key,
        options=options,
        builtin_keys={e.template.key for e in entries if e.built_in},
        org_keys=_replacing_keys(entries),
    )
    history = await authoring.published_versions(session, entry.template.id)
    users = {row.published_by for row in history if row.published_by}
    if entry.draft and entry.draft.created_by:
        users.add(entry.draft.created_by)
    names = await member_names(session, users)
    latest = entry.published
    return LibraryTemplateDetail(
        **summary.model_dump(),
        published=PublishedTemplateVersion(
            version=latest.version,
            published_at=latest.published_at,
            published_by=names.get(latest.published_by) if latest.published_by else None,
            definition=TemplateDefinition.model_validate(latest.definition),
            schema=to_wire(None, latest.compiled_schema),
        )
        if latest
        else None,
        draft=TemplateDraft(
            version=entry.draft.version,
            revision=entry.draft.revision,
            updated_at=entry.draft.updated_at,
            updated_by=names.get(entry.draft.created_by) if entry.draft.created_by else None,
            definition=TemplateDefinition.model_validate(entry.draft.definition),
            schema=to_wire(None, entry.draft.compiled_schema),
        )
        if entry.draft
        else None,
        history=[
            TemplateVersionOut(
                version=row.version,
                published_at=row.published_at,
                published_by=names.get(row.published_by) if row.published_by else None,
            )
            for row in history
        ],
    )


async def _audit(session: AsyncSession, request: Request, org: OrgContext, action: str, **meta: Any) -> None:
    await record(
        session,
        action,
        organization_id=org.org_id,
        actor_user_id=org.user_id,
        subject=str(meta.get("key")) if meta.get("key") else None,
        meta=meta,
        ip=client_ip(request),
    )


# ---- the library -------------------------------------------------------------------------------------


async def _check_custom_template_limit(session: AsyncSession, request: Request, org: OrgContext) -> None:
    """Plans (§14.2): Free has built-ins only, Starter three custom templates; archived ones don't count."""
    ent = await entitlements(session, request.app.state.settings, org.org_id)
    ent.require("custom_templates")
    if ent.limit("custom_templates") is not None:
        ent.check_limit("custom_templates", await authoring.active_count(session, org.org_id), what="custom templates")


@router.get("", operation_id="listTemplateLibrary")
async def list_library(
    org: Reader, include_archived: Annotated[bool, Query(description="Also the org's archived templates.")] = False
) -> list[LibraryTemplate]:
    """The organization's templates, then the built-in gallery."""
    async with org.session() as session:
        entries = await authoring.library(session, include_archived=include_archived)
        default_key, options = await _org_state(session, org.org_id)
        everything = entries if include_archived else await authoring.library(session, include_archived=True)
    builtin_keys = {e.template.key for e in everything if e.built_in}
    org_keys = _replacing_keys(everything)
    return [
        _summary(entry, default_key=default_key, options=options, builtin_keys=builtin_keys, org_keys=org_keys)
        for entry in entries
    ]


@router.post("", operation_id="createTemplate", status_code=status.HTTP_201_CREATED)
async def create_template(body: TemplateCreateIn, request: Request, org: Manager) -> LibraryTemplateDetail:
    """A new template whose first draft is `definition`, or a copy of `copy_of` (duplicate to customize)."""
    if (body.definition is None) == (body.copy_of is None):
        raise APIError(400, "invalid_request", "Send either `definition` or `copy_of`.")
    now = clock.utcnow()
    async with org.session() as session:
        await _check_custom_template_limit(session, request, org)
        if body.copy_of is not None:
            source = (
                await authoring.builtin_template(session, body.copy_of.key)
                if body.copy_of.built_in
                else await authoring.org_template(session, body.copy_of.key)
            )
            version = await authoring.published_version(session, source.id, body.copy_of.version)
            raw: dict[str, Any] = dict(version.definition)
        else:
            assert body.definition is not None
            raw = dict(body.definition)
        if body.name is not None:
            raw["name"] = body.name
        definition = authoring.require_definition(raw)
        await authoring.create(
            session, org_id=org.org_id, user_id=org.user_id, key=body.key, definition=definition, now=now
        )
        await _audit(
            session,
            request,
            org,
            "template.created",
            key=body.key,
            copy_of=body.copy_of.model_dump() if body.copy_of else None,
        )
        return await _detail(session, org, body.key, built_in=False)


@router.post("/compile", operation_id="compileTemplate")
async def compile_template(body: TemplateCompileIn, org: Reader) -> TemplateCompileResult:
    """Check a definition and show its portable schema, without saving anything (the builder's live preview)."""
    definition, problems = authoring.parse_definition(body.definition)
    if definition is None:
        return TemplateCompileResult(
            valid=False,
            problems=[TemplateProblem(path=p.path, message=p.message) for p in problems],
            schema=None,
            field_count=None,
        )
    return TemplateCompileResult(
        valid=True,
        problems=[],
        schema=to_wire(None, compile_schema(definition)),
        field_count=authoring.field_count(definition),
    )


@router.get("/{key}", operation_id="getTemplateDetail", response_model_by_alias=True)
async def get_template(key: str, org: Reader, built_in: BuiltInQuery = False) -> LibraryTemplateDetail:
    async with org.session() as session:
        return await _detail(session, org, key, built_in=built_in)


@router.get("/{key}/versions/{version}", operation_id="getTemplateVersion", response_model_by_alias=True)
async def get_template_version(
    key: str, version: int, org: Reader, built_in: BuiltInQuery = False
) -> PublishedTemplateVersion:
    async with org.session() as session:
        template = (
            await authoring.builtin_template(session, key) if built_in else await authoring.org_template(session, key)
        )
        row = await authoring.published_version(session, template.id, version)
        names = await member_names(session, {row.published_by} if row.published_by else set())
    return PublishedTemplateVersion(
        version=row.version,
        published_at=row.published_at,
        published_by=names.get(row.published_by) if row.published_by else None,
        definition=TemplateDefinition.model_validate(row.definition),
        schema=to_wire(None, row.compiled_schema),
    )


# ---- the draft ---------------------------------------------------------------------------------------


@router.put("/{key}/draft", operation_id="saveTemplateDraft", response_model_by_alias=True)
async def save_draft(key: str, body: TemplateDraftIn, org: Manager) -> LibraryTemplateDetail:
    definition = authoring.require_definition(body.definition)
    async with org.session() as session:
        template = await authoring.org_template(session, key, for_update=True)
        await authoring.save_draft(
            session, template, definition=definition, revision=body.revision, user_id=org.user_id, now=clock.utcnow()
        )
        return await _detail(session, org, key, built_in=False)


@router.delete("/{key}/draft", operation_id="discardTemplateDraft", response_model_by_alias=True)
async def discard_draft(
    key: str, request: Request, org: Manager, revision: Annotated[int, Query(description="The draft revision.")]
) -> LibraryTemplateDetail:
    async with org.session() as session:
        template = await authoring.org_template(session, key, for_update=True)
        version = await authoring.discard_draft(session, template, revision=revision)
        await _audit(session, request, org, "template.draft_discarded", key=key, version=version)
        return await _detail(session, org, key, built_in=False)


@router.post("/{key}/publish", operation_id="publishTemplate", response_model_by_alias=True)
async def publish_template(key: str, body: TemplateRevisionIn, request: Request, org: Manager) -> LibraryTemplateDetail:
    """The draft becomes the next immutable version; uploads naming the template use it from now on."""
    async with org.session() as session:
        template = await authoring.org_template(session, key, for_update=True)
        published = await authoring.publish(
            session, template, revision=body.revision, user_id=org.user_id, now=clock.utcnow()
        )
        await _audit(session, request, org, "template.published", key=key, version=published.version)
        return await _detail(session, org, key, built_in=False)


@router.post("/{key}/archive", operation_id="archiveTemplate", response_model_by_alias=True)
async def archive_template(key: str, request: Request, org: Manager) -> LibraryTemplateDetail:
    async with org.session() as session:
        template = await authoring.org_template(session, key, for_update=True)
        default_key = await default_template_key(session, org.org_id)
        await authoring.archive(session, template, default_key=default_key, now=clock.utcnow())
        await _audit(session, request, org, "template.archived", key=key)
        return await _detail(session, org, key, built_in=False)


@router.post("/{key}/restore", operation_id="restoreTemplate", response_model_by_alias=True)
async def restore_template(key: str, request: Request, org: Manager) -> LibraryTemplateDetail:
    async with org.session() as session:
        template = await authoring.org_template(session, key, for_update=True)
        if template.archived_at is not None:
            await _check_custom_template_limit(session, request, org)
        await authoring.restore(session, template)
        await _audit(session, request, org, "template.restored", key=key)
        return await _detail(session, org, key, built_in=False)


# ---- test on sample ----------------------------------------------------------------------------------


def _test_out(test: TemplateTest, sample: Extraction | None, names: dict[uuid.UUID, str]) -> TemplateTestRun:
    definition = TemplateDefinition.model_validate(test.definition) if test.definition is not None else None
    return TemplateTestRun(
        id=encode_public_id("tst", test.id),
        status=test.status,  # type: ignore[arg-type]
        document=TemplateTestDocument(
            id=encode_public_id("ext", test.extraction_id),
            file_name=sample.file_name if sample else None,
            pages=sample.page_count if sample else None,
        ),
        created_at=test.created_at,
        started_at=test.started_at,
        finished_at=test.finished_at,
        created_by=names.get(test.created_by) if test.created_by else None,
        pages=test.pages,
        billed_pages=test.billed_pages,
        input_route=test.input_route,
        provider=test.provider,
        model=test.model,
        fallback_depth=test.fallback_depth,
        escalated=test.escalated,
        review_reasons=list(test.review_reasons or []),
        data=to_wire(definition, test.data) if test.data is not None else None,
        validation=ValidationOut.model_validate(test.validation) if test.validation is not None else None,
        definition=definition,
        error=TemplateTestError(code=test.failure_code, message=test.failure_message or "")
        if test.failure_code
        else None,
        purged=test.purged_at is not None,
    )


async def _tests_out(session: AsyncSession, tests: list[TemplateTest]) -> list[TemplateTestRun]:
    samples = {
        row.id: row
        for row in (
            await session.execute(select(Extraction).where(Extraction.id.in_({t.extraction_id for t in tests})))
        ).scalars()
    }
    names = await member_names(session, {t.created_by for t in tests if t.created_by})
    return [_test_out(test, samples.get(test.extraction_id), names) for test in tests]


def _decode(prefix: str, value: str, what: str) -> uuid.UUID:
    try:
        return decode_public_id(prefix, value)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", f"No such {what}.") from None


@router.post("/{key}/tests", operation_id="startTemplateTest", status_code=status.HTTP_202_ACCEPTED)
async def start_test(key: str, body: TemplateTestIn, request: Request, org: Manager) -> TemplateTestRun:
    """Run `definition` on the sample document in the background (charged like a re-run; D-035). Poll
    `GET …/tests/{id}` for the result."""
    definition = authoring.require_definition(body.definition)
    sample_id = _decode("ext", body.document, "document")
    await enforce_org_limits(request, org.org_id, "upload")
    async with org.session() as session:
        template = await authoring.org_template(session, key)
        if template.archived_at is not None:
            raise APIError(400, "template_archived", "This template is archived. Restore it to test it.")
        sample = (
            await session.execute(
                select(Extraction).where(Extraction.id == sample_id, Extraction.deleted_at.is_(None)).with_for_update()
            )
        ).scalar_one_or_none()
        if sample is None:
            raise APIError(404, "not_found", "No such document.")
        test = await testing.start(
            session,
            request.app.state.job_queue,
            request.app.state.credits,
            template=template,
            definition=definition,
            sample=sample,
            user_id=org.user_id,
            now=clock.utcnow(),
        )
        await _audit(
            session,
            request,
            org,
            "template.tested",
            key=key,
            test=encode_public_id("tst", test.id),
            document=body.document,
            pages=test.pages,
        )
        return (await _tests_out(session, [test]))[0]


@router.get("/{key}/tests", operation_id="listTemplateTests")
async def list_tests(key: str, org: Reader) -> list[TemplateTestRun]:
    """The template's latest test runs, newest first."""
    async with org.session() as session:
        template = await authoring.org_template(session, key)
        tests = list(
            (
                await session.execute(
                    select(TemplateTest)
                    .where(TemplateTest.template_id == template.id)
                    .order_by(TemplateTest.created_at.desc(), TemplateTest.id.desc())
                    .limit(RECENT_TESTS)
                )
            ).scalars()
        )
        return await _tests_out(session, tests)


@router.get("/{key}/tests/{test_id}", operation_id="getTemplateTest")
async def get_test(key: str, test_id: str, org: Reader) -> TemplateTestRun:
    async with org.session() as session:
        template = await authoring.org_template(session, key)
        test = (
            await session.execute(
                select(TemplateTest).where(
                    TemplateTest.id == _decode("tst", test_id, "test run"), TemplateTest.template_id == template.id
                )
            )
        ).scalar_one_or_none()
        if test is None:
            raise APIError(404, "not_found", "No such test run.")
        return (await _tests_out(session, [test]))[0]
