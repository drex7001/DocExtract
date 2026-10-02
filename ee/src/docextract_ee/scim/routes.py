"""SCIM 2.0 (RFC 7643/7644) for the organization's identity provider (`/scim/v2`, feature `scim`, D-041).

Authentication: `Authorization: Bearer dxscim_…` — a token created in Settings → Security (prefix lookup, SHA-256
compared in constant time, revocable). Resources: `Users` (filter `userName eq` / `externalId eq`, create, replace,
patch — Okta's and Entra ID's shapes —, delete) and `Groups` (filter `displayName eq`, create, replace, patch members
and name, delete); `ServiceProviderConfig`, `ResourceTypes` and `Schemas` describe what is supported (no bulk, no
sorting, no ETags, PATCH yes). A user's `userName` is its email, on one of the organization's verified domains; it
can't be changed through SCIM (the account is shared with every organization it belongs to). Deactivating or deleting
a user removes the membership (the last owner can't be removed); group membership decides the role
(`scim/service.py`). Every change is audited; 600 requests per minute per organization.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import client_ip
from docextract.auth.models import User
from docextract.auth.service import normalize_email
from docextract.billing.entitlements import Entitlements, entitlements
from docextract.db.engine import Database
from docextract.db.rls import scoped_session, tenant_session
from docextract.edition import ee_feature_enabled
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id, uuid7
from docextract.logs import get_logger
from docextract_ee.domains.service import email_domain, verified_domains
from docextract_ee.models import ScimGroup, ScimGroupMember, ScimToken, ScimUser
from docextract_ee.provisioning import find_or_create_user
from docextract_ee.scim.service import forget_user, sync_membership, token_prefix

log = get_logger("docextract_ee.scim")

router = APIRouter(prefix="/scim/v2", include_in_schema=False)

SCIM_JSON = "application/scim+json"
USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
LAST_USED_INTERVAL = timedelta(minutes=1)
MAX_COUNT = 200
RATE_PER_MIN = 600
_FILTER = re.compile(r'^\s*([A-Za-z.]+)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.IGNORECASE)
_MEMBER_PATH = re.compile(r'^members\[value eq "([^"]+)"\]$', re.IGNORECASE)


class ScimError(Exception):
    def __init__(self, status: int, detail: str, scim_type: str | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.scim_type = scim_type

    def response(self) -> JSONResponse:
        body: dict[str, Any] = {"schemas": [ERROR_SCHEMA], "status": str(self.status), "detail": self.detail}
        if self.scim_type:
            body["scimType"] = self.scim_type
        return JSONResponse(body, status_code=self.status, media_type=SCIM_JSON)


def _json(body: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, media_type=SCIM_JSON)


@dataclass(frozen=True)
class ScimContext:
    org_id: uuid.UUID
    token_id: uuid.UUID
    db: Database
    ent: Entitlements
    ip: str | None
    base_url: str


async def _context(request: Request) -> ScimContext:
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header[:7].lower() == "bearer " else ""
    prefix = token_prefix(token)
    if prefix is None:
        raise ScimError(401, "Missing or invalid bearer token.")
    db: Database = request.app.state.db
    async with db.sessionmaker() as session:
        found = (
            await session.execute(text("SELECT token_id, organization_id FROM ee_scim_token_lookup(:p)"), {"p": prefix})
        ).one_or_none()
    if found is None:
        raise ScimError(401, "Missing or invalid bearer token.")
    now = clock.utcnow()
    async with tenant_session(db, found.organization_id) as session:
        row = await session.get(ScimToken, found.token_id)
        if (
            row is None
            or row.revoked_at is not None
            or not hmac.compare_digest(row.token_hash, hashlib.sha256(token.encode()).digest())
        ):
            raise ScimError(401, "Missing or invalid bearer token.")
        if row.last_used_at is None or now - row.last_used_at >= LAST_USED_INTERVAL:
            await session.execute(update(ScimToken).where(ScimToken.id == row.id).values(last_used_at=now))
        ent = await entitlements(session, request.app.state.settings, found.organization_id)
    if not ee_feature_enabled("scim") or not ent.has("scim"):
        raise ScimError(403, "SCIM provisioning is not included in this organization's plan or licence.")
    limited = await request.app.state.rate_limiter.hit(f"scim:{found.organization_id}", limit=RATE_PER_MIN, window_s=60)
    if not limited.allowed:
        raise ScimError(429, "Too many requests.")
    return ScimContext(
        org_id=found.organization_id,
        token_id=found.token_id,
        db=db,
        ent=ent,
        ip=client_ip(request),
        base_url=f"{request.app.state.settings.public_origin}/scim/v2",
    )


Handler = Callable[[ScimContext], Awaitable[Response]]


async def _run(request: Request, handler: Handler) -> Response:
    try:
        return await handler(await _context(request))
    except ScimError as exc:
        return exc.response()
    except APIError as exc:  # entitlements (member limit) and core refusals
        return ScimError(exc.status_code if exc.status_code != 403 else 403, exc.message, None).response()


async def _body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        raise ScimError(400, "The body is not JSON.", "invalidSyntax") from None
    if not isinstance(body, dict):
        raise ScimError(400, "The body must be a JSON object.", "invalidSyntax")
    return body


def _page(request: Request) -> tuple[int, int]:
    try:
        start = max(int(request.query_params.get("startIndex", "1")), 1)
        count = min(max(int(request.query_params.get("count", "100")), 0), MAX_COUNT)
    except ValueError:
        raise ScimError(400, "startIndex and count must be integers.", "invalidValue") from None
    return start, count


def _filter(request: Request, allowed: set[str]) -> tuple[str, str] | None:
    raw = request.query_params.get("filter")
    if not raw:
        return None
    match = _FILTER.match(raw)
    if match is None or match.group(1).lower() not in allowed:
        supported = ", ".join(sorted(allowed))
        raise ScimError(400, f'Only `<attribute> eq "<value>"` filters on {supported} are supported.', "invalidFilter")
    return match.group(1).lower(), match.group(2).replace('\\"', '"')


def _list(resources: list[dict[str, Any]], total: int, start: int) -> JSONResponse:
    return _json(
        {
            "schemas": [LIST_SCHEMA],
            "totalResults": total,
            "startIndex": start,
            "itemsPerPage": len(resources),
            "Resources": resources,
        }
    )


def _iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _decode(prefix: str, public_id: str) -> uuid.UUID:
    try:
        return decode_public_id(prefix, public_id)
    except InvalidPublicIdError:
        raise ScimError(404, "Resource not found.") from None


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise ScimError(400, "`active` must be a boolean.", "invalidValue")


async def _audit(session: AsyncSession, ctx: ScimContext, action: str, subject: str, **meta: Any) -> None:
    await record(session, f"scim.{action}", organization_id=ctx.org_id, subject=subject, meta=meta or None, ip=ctx.ip)


# ---- discovery --------------------------------------------------------------------------------------------------


@router.get("/ServiceProviderConfig")
async def service_provider_config(request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        return _json(
            {
                "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
                "patch": {"supported": True},
                "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
                "filter": {"supported": True, "maxResults": MAX_COUNT},
                "changePassword": {"supported": False},
                "sort": {"supported": False},
                "etag": {"supported": False},
                "authenticationSchemes": [
                    {"type": "oauthbearertoken", "name": "Bearer token", "description": "A DocExtract SCIM token."}
                ],
                "meta": {"resourceType": "ServiceProviderConfig", "location": f"{ctx.base_url}/ServiceProviderConfig"},
            }
        )

    return await _run(request, handle)


@router.get("/ResourceTypes")
async def resource_types(request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        types = [
            {"id": "User", "name": "User", "endpoint": "/Users", "schema": USER_SCHEMA},
            {"id": "Group", "name": "Group", "endpoint": "/Groups", "schema": GROUP_SCHEMA},
        ]
        resources = [
            {
                **item,
                "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ResourceType"],
                "meta": {"resourceType": "ResourceType", "location": f"{ctx.base_url}/ResourceTypes/{item['id']}"},
            }
            for item in types
        ]
        return _list(resources, len(resources), 1)

    return await _run(request, handle)


@router.get("/Schemas")
async def schemas(request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        def attribute(name: str, kind: str = "string", **extra: Any) -> dict[str, Any]:
            return {
                "name": name,
                "type": kind,
                "multiValued": False,
                "required": False,
                "mutability": "readWrite",
                "returned": "default",
                "uniqueness": "none",
                **extra,
            }

        resources = [
            {
                "id": USER_SCHEMA,
                "name": "User",
                "attributes": [
                    attribute("userName", required=True, uniqueness="server", mutability="immutable"),
                    attribute("name", "complex"),
                    attribute("displayName"),
                    attribute("active", "boolean"),
                    attribute("emails", "complex", multiValued=True),
                    attribute("externalId"),
                ],
            },
            {
                "id": GROUP_SCHEMA,
                "name": "Group",
                "attributes": [
                    attribute("displayName", required=True, uniqueness="server"),
                    attribute("members", "complex", multiValued=True),
                    attribute("externalId"),
                ],
            },
        ]
        return _list(resources, len(resources), 1)

    return await _run(request, handle)


# ---- users ------------------------------------------------------------------------------------------------------


async def _user_resource(session: AsyncSession, ctx: ScimContext, state: ScimUser) -> dict[str, Any]:
    groups = (
        await session.execute(
            select(ScimGroup.id, ScimGroup.display_name)
            .join(ScimGroupMember, ScimGroupMember.group_id == ScimGroup.id)
            .where(ScimGroup.organization_id == ctx.org_id, ScimGroupMember.user_id == state.user_id)
        )
    ).all()
    public = encode_public_id("usr", state.user_id)
    resource: dict[str, Any] = {
        "schemas": [USER_SCHEMA],
        "id": public,
        "userName": state.user_name,
        "name": {"formatted": state.display_name},
        "displayName": state.display_name,
        "emails": [{"value": state.user_name, "type": "work", "primary": True}],
        "active": state.active,
        "groups": [{"value": encode_public_id("grp", gid), "display": name} for gid, name in groups],
        "meta": {
            "resourceType": "User",
            "created": _iso(state.created_at),
            "lastModified": _iso(state.updated_at),
            "location": f"{ctx.base_url}/Users/{public}",
        },
    }
    if state.external_id:
        resource["externalId"] = state.external_id
    return resource


async def _load_user(session: AsyncSession, ctx: ScimContext, public_id: str) -> ScimUser:
    state = await session.get(ScimUser, (ctx.org_id, _decode("usr", public_id)))
    if state is None:
        raise ScimError(404, "User not found.")
    return state


def _display_name(body: dict[str, Any]) -> str | None:
    name = body.get("name") if isinstance(body.get("name"), dict) else {}
    assert isinstance(name, dict)
    formatted = name.get("formatted") or body.get("displayName")
    if not formatted:
        parts = [name.get("givenName"), name.get("familyName")]
        formatted = " ".join(str(part) for part in parts if part) or None
    return str(formatted)[:200] if formatted else None


@router.get("/Users")
async def list_users(request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        start, count = _page(request)
        query = select(ScimUser).where(ScimUser.organization_id == ctx.org_id)
        found = _filter(request, {"username", "externalid", "id"})
        if found is not None:
            attribute, value = found
            if attribute == "username":
                query = query.where(ScimUser.user_name == normalize_email(value))
            elif attribute == "externalid":
                query = query.where(ScimUser.external_id == value)
            else:
                query = query.where(ScimUser.user_id == _decode("usr", value))
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            total = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
            rows = (
                (await session.execute(query.order_by(ScimUser.created_at).offset(start - 1).limit(count)))
                .scalars()
                .all()
            )
            resources = [await _user_resource(session, ctx, state) for state in rows]
        return _list(resources, int(total), start)

    return await _run(request, handle)


@router.get("/Users/{user_id}")
async def get_user(user_id: str, request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            return _json(await _user_resource(session, ctx, await _load_user(session, ctx, user_id)))

    return await _run(request, handle)


@router.post("/Users")
async def create_user(request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        body = await _body(request)
        raw = body.get("userName")
        if not isinstance(raw, str) or "@" not in raw:
            raise ScimError(400, "`userName` must be the person's email address.", "invalidValue")
        email = normalize_email(raw)
        async with tenant_session(ctx.db, ctx.org_id) as session:
            if email_domain(email) not in await verified_domains(session, ctx.org_id):
                raise ScimError(
                    400, f"{email_domain(email)} is not a verified domain of this organization.", "invalidValue"
                )
        name = _display_name(body)
        user_id = await find_or_create_user(ctx.db, email, name, via="scim", ip=ctx.ip)
        now = clock.utcnow()
        async with scoped_session(ctx.db, org_id=ctx.org_id, user_id=user_id) as session:
            if await session.get(ScimUser, (ctx.org_id, user_id)) is not None:
                raise ScimError(409, "A user with that userName exists.", "uniqueness")
            account_name = (await session.execute(select(User.name).where(User.id == user_id))).scalar_one()
            external = body.get("externalId")
            state = ScimUser(
                organization_id=ctx.org_id,
                user_id=user_id,
                user_name=email,
                display_name=name or account_name,
                external_id=str(external)[:255] if external else None,
                active=_bool(body.get("active", True)),
                created_at=now,
                updated_at=now,
            )
            session.add(state)
            await session.flush()
            await sync_membership(session, ctx.org_id, user_id, ctx.ent, ip=ctx.ip)
            await _audit(session, ctx, "user_created", email, active=state.active)
            return _json(await _user_resource(session, ctx, state), 201)

    return await _run(request, handle)


async def _apply_user_changes(
    session: AsyncSession, ctx: ScimContext, state: ScimUser, changes: dict[str, Any]
) -> None:
    if "userName" in changes and normalize_email(str(changes["userName"])) != state.user_name:
        raise ScimError(400, "`userName` (the email address) can't be changed through SCIM.", "mutability")
    if changes.get("displayName"):
        state.display_name = str(changes["displayName"])[:200]
    if "externalId" in changes:
        state.external_id = str(changes["externalId"])[:255] if changes["externalId"] else None
    if "active" in changes:
        state.active = _bool(changes["active"])
    state.updated_at = clock.utcnow()
    await session.flush()
    await sync_membership(session, ctx.org_id, state.user_id, ctx.ent, ip=ctx.ip)


@router.put("/Users/{user_id}")
async def replace_user(user_id: str, request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        body = await _body(request)
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            state = await _load_user(session, ctx, user_id)
            changes: dict[str, Any] = {key: body[key] for key in ("userName", "externalId", "active") if key in body}
            changes["displayName"] = _display_name(body)
            await _apply_user_changes(session, ctx, state, changes)
            await _audit(session, ctx, "user_replaced", state.user_name, active=state.active)
            return _json(await _user_resource(session, ctx, state))

    return await _run(request, handle)


def _user_patch(operations: list[Any]) -> dict[str, Any]:
    """Okta (`{"op": "replace", "value": {"active": false}}`) and Entra (`{"op": "Replace", "path": "active",
    "value": "False"}`) shapes → plain attribute changes; name / email paths are accepted and ignored."""
    changes: dict[str, Any] = {}
    for operation in operations:
        if not isinstance(operation, dict) or str(operation.get("op", "")).lower() not in ("replace", "add"):
            raise ScimError(400, "Only `add` and `replace` operations are supported on users.", "invalidSyntax")
        path, value = operation.get("path"), operation.get("value")
        if path is None:
            if not isinstance(value, dict):
                raise ScimError(400, "An operation without a path needs an object value.", "invalidSyntax")
            changes.update(
                {key: item for key, item in value.items() if key in ("active", "externalId", "userName", "displayName")}
            )
        elif str(path) in ("active", "externalId", "userName", "displayName"):
            changes[str(path)] = value
    return changes


@router.patch("/Users/{user_id}")
async def patch_user(user_id: str, request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        body = await _body(request)
        operations = body.get("Operations")
        if not isinstance(operations, list):
            raise ScimError(400, "`Operations` is required.", "invalidSyntax")
        changes = _user_patch(operations)
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            state = await _load_user(session, ctx, user_id)
            await _apply_user_changes(session, ctx, state, changes)
            await _audit(session, ctx, "user_updated", state.user_name, changes=sorted(changes), active=state.active)
            return _json(await _user_resource(session, ctx, state))

    return await _run(request, handle)


@router.delete("/Users/{user_id}")
async def delete_user(user_id: str, request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            state = await _load_user(session, ctx, user_id)
            person, name = state.user_id, state.user_name
            await forget_user(session, ctx.org_id, person)
            await session.flush()
            await sync_membership(session, ctx.org_id, person, ctx.ent, ip=ctx.ip)
            await _audit(session, ctx, "user_deleted", name)
        return Response(status_code=204)

    return await _run(request, handle)


# ---- groups -----------------------------------------------------------------------------------------------------


async def _group_resource(session: AsyncSession, ctx: ScimContext, group: ScimGroup) -> dict[str, Any]:
    members = (
        await session.execute(
            select(ScimUser.user_id, ScimUser.user_name)
            .join(ScimGroupMember, ScimGroupMember.user_id == ScimUser.user_id)
            .where(ScimGroupMember.group_id == group.id, ScimUser.organization_id == ctx.org_id)
            .order_by(ScimUser.user_name)
        )
    ).all()
    public = encode_public_id("grp", group.id)
    resource: dict[str, Any] = {
        "schemas": [GROUP_SCHEMA],
        "id": public,
        "displayName": group.display_name,
        "members": [{"value": encode_public_id("usr", uid), "display": email} for uid, email in members],
        "meta": {
            "resourceType": "Group",
            "created": _iso(group.created_at),
            "lastModified": _iso(group.updated_at),
            "location": f"{ctx.base_url}/Groups/{public}",
        },
    }
    if group.external_id:
        resource["externalId"] = group.external_id
    return resource


async def _load_group(session: AsyncSession, ctx: ScimContext, public_id: str) -> ScimGroup:
    group = await session.get(ScimGroup, _decode("grp", public_id))
    if group is None or group.organization_id != ctx.org_id:
        raise ScimError(404, "Group not found.")
    return group


async def _member_ids(session: AsyncSession, ctx: ScimContext, values: list[Any]) -> set[uuid.UUID]:
    """SCIM user ids of this organization's provisioned users (others are ignored, as IdPs expect)."""
    wanted = set()
    for value in values:
        raw = value.get("value") if isinstance(value, dict) else value
        try:
            wanted.add(decode_public_id("usr", str(raw)))
        except InvalidPublicIdError:
            continue
    if not wanted:
        return set()
    known = await session.execute(
        select(ScimUser.user_id).where(ScimUser.organization_id == ctx.org_id, ScimUser.user_id.in_(wanted))
    )
    return set(known.scalars())


async def _set_members(
    session: AsyncSession, ctx: ScimContext, group: ScimGroup, add: set[uuid.UUID], remove: set[uuid.UUID]
) -> set[uuid.UUID]:
    current = set(
        (await session.execute(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == group.id))).scalars()
    )
    for user_id in add - current:
        session.add(ScimGroupMember(organization_id=ctx.org_id, group_id=group.id, user_id=user_id))
    for user_id in remove & current:
        member = await session.get(ScimGroupMember, (group.id, user_id))
        if member is not None:
            await session.delete(member)
    await session.flush()
    return (add - current) | (remove & current)


async def _resync(session: AsyncSession, ctx: ScimContext, user_ids: set[uuid.UUID]) -> None:
    for user_id in user_ids:
        await sync_membership(session, ctx.org_id, user_id, ctx.ent, ip=ctx.ip)


@router.get("/Groups")
async def list_groups(request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        start, count = _page(request)
        query = select(ScimGroup).where(ScimGroup.organization_id == ctx.org_id)
        found = _filter(request, {"displayname", "externalid", "id"})
        if found is not None:
            attribute, value = found
            if attribute == "displayname":
                query = query.where(func.lower(ScimGroup.display_name) == value.lower())
            elif attribute == "externalid":
                query = query.where(ScimGroup.external_id == value)
            else:
                query = query.where(ScimGroup.id == _decode("grp", value))
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            total = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
            groups = (
                (await session.execute(query.order_by(ScimGroup.display_name).offset(start - 1).limit(count)))
                .scalars()
                .all()
            )
            resources = [await _group_resource(session, ctx, group) for group in groups]
        return _list(resources, int(total), start)

    return await _run(request, handle)


@router.get("/Groups/{group_id}")
async def get_group(group_id: str, request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            return _json(await _group_resource(session, ctx, await _load_group(session, ctx, group_id)))

    return await _run(request, handle)


@router.post("/Groups")
async def create_group(request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        body = await _body(request)
        name = body.get("displayName")
        if not isinstance(name, str) or not name.strip():
            raise ScimError(400, "`displayName` is required.", "invalidValue")
        now = clock.utcnow()
        try:
            async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
                group = ScimGroup(
                    id=uuid7(),
                    organization_id=ctx.org_id,
                    display_name=name.strip()[:255],
                    external_id=str(body["externalId"])[:255] if body.get("externalId") else None,
                    created_at=now,
                    updated_at=now,
                )
                session.add(group)
                await session.flush()
                members = await _member_ids(session, ctx, list(body.get("members") or []))
                await _resync(session, ctx, await _set_members(session, ctx, group, members, set()))
                await _audit(session, ctx, "group_created", group.display_name, members=len(members))
                return _json(await _group_resource(session, ctx, group), 201)
        except IntegrityError:
            raise ScimError(409, "A group with that displayName exists.", "uniqueness") from None

    return await _run(request, handle)


@router.put("/Groups/{group_id}")
async def replace_group(group_id: str, request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        body = await _body(request)
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            group = await _load_group(session, ctx, group_id)
            if isinstance(body.get("displayName"), str) and body["displayName"].strip():
                group.display_name = body["displayName"].strip()[:255]
            members = await _member_ids(session, ctx, list(body.get("members") or []))
            current = set(
                (
                    await session.execute(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == group.id))
                ).scalars()
            )
            group.updated_at = clock.utcnow()
            await _resync(session, ctx, await _set_members(session, ctx, group, members, current - members))
            await _audit(session, ctx, "group_replaced", group.display_name, members=len(members))
            return _json(await _group_resource(session, ctx, group))

    return await _run(request, handle)


@router.patch("/Groups/{group_id}")
async def patch_group(group_id: str, request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        body = await _body(request)
        operations = body.get("Operations")
        if not isinstance(operations, list):
            raise ScimError(400, "`Operations` is required.", "invalidSyntax")
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            group = await _load_group(session, ctx, group_id)
            changed: set[uuid.UUID] = set()
            for operation in operations:
                if not isinstance(operation, dict):
                    raise ScimError(400, "Every operation must be an object.", "invalidSyntax")
                op = str(operation.get("op", "")).lower()
                path = str(operation.get("path") or "")
                value = operation.get("value")
                member_path = _MEMBER_PATH.match(path)
                if path.lower() == "members" or member_path:
                    values = value if isinstance(value, list) else ([value] if value is not None else [])
                    if member_path:
                        values = [member_path.group(1)]
                    members = await _member_ids(session, ctx, values)
                    if op == "add":
                        changed |= await _set_members(session, ctx, group, members, set())
                    elif op == "remove":
                        if path.lower() == "members" and not values:  # remove every member
                            members = set(
                                (
                                    await session.execute(
                                        select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == group.id)
                                    )
                                ).scalars()
                            )
                        changed |= await _set_members(session, ctx, group, set(), members)
                    elif op == "replace":
                        current = set(
                            (
                                await session.execute(
                                    select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == group.id)
                                )
                            ).scalars()
                        )
                        changed |= await _set_members(session, ctx, group, members, current - members)
                    else:
                        raise ScimError(400, f"Unsupported operation `{op}`.", "invalidSyntax")
                elif op in ("replace", "add") and (
                    path.lower() == "displayname" or (not path and isinstance(value, dict))
                ):
                    name = value.get("displayName") if isinstance(value, dict) else value
                    if isinstance(name, str) and name.strip():
                        group.display_name = name.strip()[:255]
                    if isinstance(value, dict) and value.get("externalId"):
                        group.external_id = str(value["externalId"])[:255]
                elif op in ("replace", "add") and path.lower() == "externalid":
                    group.external_id = str(value)[:255] if value else None
                else:
                    raise ScimError(400, f"Unsupported operation `{op}` on `{path or '(none)'}`.", "invalidPath")
            group.updated_at = clock.utcnow()
            try:
                await session.flush()
            except IntegrityError:
                raise ScimError(409, "A group with that displayName exists.", "uniqueness") from None
            await _resync(session, ctx, changed)
            await _audit(session, ctx, "group_updated", group.display_name, members_changed=len(changed))
            return _json(await _group_resource(session, ctx, group))

    return await _run(request, handle)


@router.delete("/Groups/{group_id}")
async def delete_group(group_id: str, request: Request) -> Response:
    async def handle(ctx: ScimContext) -> Response:
        async with scoped_session(ctx.db, org_id=ctx.org_id) as session:
            group = await _load_group(session, ctx, group_id)
            members = set(
                (
                    await session.execute(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == group.id))
                ).scalars()
            )
            name = group.display_name
            await session.delete(group)
            await session.flush()
            await _resync(session, ctx, members)
            await _audit(session, ctx, "group_deleted", name)
        return Response(status_code=204)

    return await _run(request, handle)
