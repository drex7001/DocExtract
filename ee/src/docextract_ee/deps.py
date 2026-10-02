"""Dependencies shared by the ee routes: an organization context whose plan (cloud) or licence (self-hosted) includes
the route's feature — checked on every request, so a lapsed licence switches the feature off without a restart."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import Depends, Request

from docextract.auth.deps import OrgContext, require_permission
from docextract.auth.permissions import Permission
from docextract.billing.entitlements import entitlements


def feature_org(
    feature: str, permission: Permission, *, check_reads: bool = True
) -> Callable[..., Awaitable[OrgContext]]:
    """`check_reads=False` lets GET requests through without the feature (show the settings, refuse changes)."""
    base = require_permission(permission)

    async def dependency(request: Request, org: OrgContext = Depends(base)) -> OrgContext:  # noqa: B008
        if check_reads or request.method not in ("GET", "HEAD"):
            async with org.session() as session:
                ent = await entitlements(session, request.app.state.settings, org.org_id)
            ent.require(feature)
        return org

    return dependency
