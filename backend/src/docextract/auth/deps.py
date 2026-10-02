"""FastAPI dependencies for the internal API: current user (session cookie), current organization
(`X-DocExtract-Org` header, D-013/D-024) with a permission check, and per-IP rate limits.

The organization's permissions come from the member's role, or from its custom role (M10). An organization that
requires two-factor authentication (`settings.security.require_two_factor`) refuses members without it
(`403 two_factor_required`) everywhere except reading the organization itself and leaving it.

Dependencies do their own short transactions and return plain values; handlers open their own
scoped transaction with `OrgContext.session()` / `scoped_session`.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.auth.permissions import Permission, Role, parse_permissions, role_permissions
from docextract.auth.sessions import SESSION_COOKIE, AuthContext, resolve_session
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.errors import APIError
from docextract.orgs.models import CustomRole, Membership, Organization
from docextract.ratelimit import RateLimiter, RateLimitResult

ORG_HEADER = "X-DocExtract-Org"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def app_db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


def client_ip(request: Request) -> str | None:
    # uvicorn resolves X-Forwarded-For from DOCEXTRACT_FORWARDED_ALLOW_IPS proxies into request.client.
    return request.client.host if request.client else None


def rate_limited(result: RateLimitResult) -> APIError:
    return APIError(
        429,
        "rate_limited",
        "Too many attempts. Try again later.",
        headers={"Retry-After": str(max(result.reset_after_s, 1))},
    )


def ip_rate_limit(name: str, *, limit: int = 20, window_s: int = 60) -> Callable[[Request], Awaitable[None]]:
    """Appendix A.3: 20 requests/min per IP for unauthenticated routes."""

    async def dependency(request: Request) -> None:
        limiter: RateLimiter = request.app.state.rate_limiter
        result = await limiter.hit(f"ip:{name}:{client_ip(request) or 'unknown'}", limit=limit, window_s=window_s)
        if not result.allowed:
            raise rate_limited(result)

    return dependency


_UNRESOLVED = object()


async def optional_user(request: Request) -> AuthContext | None:
    cached = getattr(request.state, "auth", _UNRESOLVED)
    if cached is not _UNRESOLVED:
        return cached  # type: ignore[return-value]
    token = request.cookies.get(SESSION_COOKIE)
    auth = await resolve_session(app_db(request), token) if token else None
    request.state.auth = auth
    return auth


async def current_user(auth: Annotated[AuthContext | None, Depends(optional_user)]) -> AuthContext:
    if auth is None:
        raise APIError(401, "not_authenticated", "Sign in to continue.")
    return auth


CurrentUser = Annotated[AuthContext, Depends(current_user)]


@dataclass(frozen=True)
class OrgContext:
    org_id: uuid.UUID
    slug: str
    name: str
    role: Role
    auth: AuthContext
    db: Database
    # A platform operator viewing the organization (M9): every permission to look, nothing that changes it.
    read_only: bool = False
    # The permissions the role (or the custom role) grants; defaults to the built-in role's.
    permissions: frozenset[Permission] | None = None
    custom_role_id: uuid.UUID | None = None
    custom_role_name: str | None = None
    # The organization requires two-factor authentication and this member hasn't enrolled.
    two_factor_missing: bool = False

    @property
    def user_id(self) -> uuid.UUID:
        return self.auth.user.id

    @property
    def granted(self) -> frozenset[Permission]:
        return self.permissions if self.permissions is not None else role_permissions(self.role)

    def can(self, permission: Permission) -> bool:
        return permission in self.granted

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """A transaction scoped to this organization and the signed-in user."""
        async with scoped_session(self.db, org_id=self.org_id, user_id=self.user_id) as session:
            yield session


def requires_two_factor(settings: dict[str, object] | None) -> bool:
    security = (settings or {}).get("security")
    return isinstance(security, dict) and security.get("require_two_factor") is True


async def resolve_org(db: Database, auth: AuthContext, slug: str) -> OrgContext:
    async with scoped_session(db, user_id=auth.user.id) as session:
        row = (
            await session.execute(
                select(
                    Organization.id,
                    Organization.slug,
                    Organization.name,
                    Organization.settings,
                    Membership.role,
                    Membership.custom_role_id,
                )
                .join(Membership, Membership.organization_id == Organization.id)
                .where(Organization.slug == slug.strip().lower(), Membership.user_id == auth.user.id)
            )
        ).one_or_none()
    custom = None
    if row is not None and row.custom_role_id is not None:
        # The custom role is tenant data: read it in the organization's own scope.
        async with scoped_session(db, org_id=row.id, user_id=auth.user.id) as session:
            custom = (
                await session.execute(
                    select(CustomRole.name, CustomRole.permissions).where(CustomRole.id == row.custom_role_id)
                )
            ).one_or_none()
    if row is None and auth.impersonating is not None:
        async with scoped_session(db, org_id=auth.impersonating) as session:
            viewed = (
                await session.execute(
                    select(Organization.id, Organization.slug, Organization.name).where(
                        Organization.id == auth.impersonating, Organization.slug == slug.strip().lower()
                    )
                )
            ).one_or_none()
        if viewed is not None:
            return OrgContext(
                org_id=viewed.id, slug=viewed.slug, name=viewed.name, role=Role.OWNER, auth=auth, db=db, read_only=True
            )
    if row is None:  # not a member looks exactly like "doesn't exist" (§6.3)
        raise APIError(404, "not_found", "Organization not found.")
    role = Role(row.role)
    return OrgContext(
        org_id=row.id,
        slug=row.slug,
        name=row.name,
        role=role,
        auth=auth,
        db=db,
        permissions=role_permissions(role, parse_permissions(custom.permissions) if custom else frozenset()),
        custom_role_id=row.custom_role_id,
        custom_role_name=custom.name if custom else None,
        two_factor_missing=requires_two_factor(row.settings) and not auth.user.totp_enabled,
    )


def require_permission(
    permission: Permission, *, allow_without_two_factor: bool = False
) -> Callable[..., Awaitable[OrgContext]]:
    async def dependency(
        request: Request,
        auth: CurrentUser,
        org: Annotated[str, Header(alias=ORG_HEADER, description="Slug of the organization to act in.")],
    ) -> OrgContext:
        context = await resolve_org(app_db(request), auth, org)
        if context.read_only and request.method not in SAFE_METHODS:
            raise APIError(403, "read_only", "You are viewing this organization as a platform operator (read-only).")
        if context.two_factor_missing and not allow_without_two_factor:
            raise APIError(
                403,
                "two_factor_required",
                "This organization requires two-factor authentication. Turn it on in your account settings.",
            )
        if not context.can(permission):
            raise APIError(403, "forbidden", "Your role in this organization does not allow this action.")
        return context

    return dependency
