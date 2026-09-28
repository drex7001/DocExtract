"""Managing the organization's API keys (`/api/internal/org/api-keys`). The key is returned once."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from docextract import clock
from docextract.audit.service import record
from docextract.auth.api_keys import ALL_SCOPES, Mode, Scope, generate_key
from docextract.auth.deps import OrgContext, client_ip, require_permission
from docextract.auth.models import ApiKey, User
from docextract.auth.permissions import Permission
from docextract.auth.schemas import Done
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id, uuid7

router = APIRouter(prefix="/org/api-keys", tags=["api-keys"])

KeyManager = Annotated[OrgContext, Depends(require_permission(Permission.API_KEYS_MANAGE))]


class ApiKeyOut(BaseModel):
    id: str
    name: str
    mode: Mode
    prefix: str
    scopes: list[Scope]
    created_at: datetime
    created_by: str | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class CreatedApiKey(ApiKeyOut):
    key: str = Field(description="The full key. Shown only once — store it now.")


def _out(row: ApiKey, creator: User | None) -> ApiKeyOut:
    return ApiKeyOut(
        id=encode_public_id("key", row.id),
        name=row.name,
        mode="test" if row.mode == "test" else "live",
        prefix=row.prefix,
        scopes=[scope for scope in ALL_SCOPES if scope in row.scopes],
        created_at=row.created_at,
        created_by=(creator.name or creator.email) if creator else None,
        last_used_at=row.last_used_at,
        revoked_at=row.revoked_at,
    )


@router.get("", operation_id="listApiKeys")
async def list_api_keys(org: KeyManager) -> list[ApiKeyOut]:
    async with org.session() as session:
        rows = (
            await session.execute(
                select(ApiKey, User).outerjoin(User, User.id == ApiKey.created_by).order_by(ApiKey.created_at.desc())
            )
        ).all()
    return [_out(row, creator) for row, creator in rows]


class CreateApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    mode: Mode = "live"
    scopes: list[Scope] = Field(default_factory=lambda: list(ALL_SCOPES), min_length=1)


@router.post("", status_code=201, operation_id="createApiKey")
async def create_api_key(body: CreateApiKeyIn, request: Request, org: KeyManager) -> CreatedApiKey:
    new = generate_key(body.mode)
    row = ApiKey(
        id=uuid7(),
        organization_id=org.org_id,
        name=body.name.strip(),
        mode=body.mode,
        prefix=new.prefix,
        hash=new.hash,
        scopes=[scope for scope in ALL_SCOPES if scope in body.scopes],
        created_by=org.user_id,
        created_at=clock.utcnow(),
    )
    async with org.session() as session:
        session.add(row)
        await session.flush()
        await record(
            session,
            "api_key.created",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=encode_public_id("key", row.id),
            meta={"name": row.name, "mode": row.mode, "scopes": row.scopes, "prefix": row.prefix},
            ip=client_ip(request),
        )
        creator = await session.get(User, org.user_id)
    return CreatedApiKey(**_out(row, creator).model_dump(), key=new.key)


@router.delete("/{key_id}", operation_id="revokeApiKey")
async def revoke_api_key(key_id: str, request: Request, org: KeyManager) -> Done:
    try:
        target = decode_public_id("key", key_id)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", "API key not found.") from None
    async with org.session() as session:
        row = await session.get(ApiKey, target)
        if row is None:
            raise APIError(404, "not_found", "API key not found.")
        if row.revoked_at is None:
            row.revoked_at = clock.utcnow()
            await record(
                session,
                "api_key.revoked",
                organization_id=org.org_id,
                actor_user_id=org.user_id,
                subject=key_id,
                meta={"name": row.name, "prefix": row.prefix},
                ip=client_ip(request),
            )
    return Done()
