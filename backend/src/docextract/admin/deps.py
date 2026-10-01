"""Access to the operator console: a signed-in platform admin (anyone else gets 404, like a route that doesn't
exist), and the admin database — the BYPASSRLS role, used here only for cross-tenant *reads* (platform-admin
analytics, §6.3). Changes to an organization go through the app role in that organization's tenant transaction.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from docextract.auth.deps import CurrentUser
from docextract.auth.sessions import AuthContext
from docextract.config import MissingSettingError, Settings
from docextract.db.engine import Database, admin_database
from docextract.errors import APIError


async def platform_admin(auth: CurrentUser) -> AuthContext:
    if not auth.user.is_platform_admin:
        raise APIError(404, "not_found", "Not found.")
    return auth


PlatformAdmin = Annotated[AuthContext, Depends(platform_admin)]


def admin_db(request: Request) -> Database:
    """Opened on first use and kept for the process (closed with the app)."""
    existing: Database | None = getattr(request.app.state, "admin_db", None)
    if existing is not None:
        return existing
    settings: Settings = request.app.state.settings
    try:
        db = admin_database(settings)
    except MissingSettingError:
        raise APIError(
            503, "admin_database_unavailable", "The operator console needs DOCEXTRACT_ADMIN_DATABASE_URL."
        ) from None
    request.app.state.admin_db = db
    return db


AdminDb = Annotated[Database, Depends(admin_db)]
