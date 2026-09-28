"""The signed-in user's own account (`/api/internal/me/*`): profile, password, sessions, 2FA."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from docextract import clock
from docextract.audit.service import record
from docextract.auth import totp
from docextract.auth.deps import CurrentUser, app_db, client_ip
from docextract.auth.models import User, UserSession
from docextract.auth.passwords import check_password_policy, hash_password, verify_password
from docextract.auth.routes import verify_second_factor
from docextract.auth.schemas import Done, UserOut
from docextract.auth.sessions import AuthContext, AuthUser, revoke_other_sessions
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id
from docextract.security.envelope import Keyring

router = APIRouter(prefix="/me", tags=["account"])

Db = Annotated[Database, Depends(app_db)]


def _keyring(request: Request) -> Keyring:
    keyring: Keyring = request.app.state.keyring
    return keyring


async def _load(db: Database, auth: AuthContext) -> User:
    async with scoped_session(db, user_id=auth.user.id) as session:
        user = await session.get(User, auth.user.id)
    if user is None:
        raise APIError(401, "not_authenticated", "Sign in to continue.")
    return user


def _require_password(user: User, password: str | None) -> None:
    """Re-authentication for sensitive changes (accounts that have a password)."""
    if user.password_hash is None:
        return
    if not password or not verify_password(user.password_hash, password)[0]:
        raise APIError(401, "invalid_credentials", "Your current password is incorrect.", field="password")


@router.get("", operation_id="getMe")
async def get_me(auth: CurrentUser) -> UserOut:
    return UserOut.of(auth.user)


class ProfileIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


@router.patch("", operation_id="updateMe")
async def update_me(body: ProfileIn, auth: CurrentUser, db: Db) -> UserOut:
    async with scoped_session(db, user_id=auth.user.id) as session:
        user = await session.get(User, auth.user.id)
        assert user is not None
        user.name = body.name.strip()
        updated = AuthUser.from_model(user)
    return UserOut.of(updated)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(max_length=1024)
    new_password: str = Field(max_length=1024)


@router.post("/password", operation_id="changePassword")
async def change_password(body: ChangePasswordIn, request: Request, auth: CurrentUser, db: Db) -> Done:
    """Change the password; every other session is signed out. Accounts without a password (OIDC
    only) set one through "Forgot password", which proves control of the email address."""
    user = await _load(db, auth)
    if user.password_hash is None:
        raise APIError(
            400, "no_password", "This account signs in with single sign-on. Use “Forgot password” to set one."
        )
    _require_password(user, body.current_password)
    check_password_policy(body.new_password, field="new_password")
    async with scoped_session(db, user_id=auth.user.id) as session:
        fresh = await session.get(User, auth.user.id)
        assert fresh is not None
        fresh.password_hash = hash_password(body.new_password)
        fresh.password_changed_at = clock.utcnow()
        await revoke_other_sessions(session, auth.user.id, keep=auth.session_id)
        await record(
            session, "user.password_changed", organization_id=None, actor_user_id=auth.user.id, ip=client_ip(request)
        )
    return Done()


class SessionOut(BaseModel):
    id: str
    created_at: datetime
    last_seen_at: datetime
    ip: str | None
    user_agent: str | None
    current: bool


@router.get("/sessions", operation_id="listMySessions")
async def list_sessions(auth: CurrentUser, db: Db) -> list[SessionOut]:
    async with scoped_session(db, user_id=auth.user.id) as session:
        rows = (await session.execute(select(UserSession).order_by(UserSession.last_seen_at.desc()))).scalars().all()
    return [
        SessionOut(
            id=encode_public_id("ses", row.id),
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
            ip=row.ip,
            user_agent=row.user_agent,
            current=row.id == auth.session_id,
        )
        for row in rows
    ]


@router.delete("/sessions/{session_id}", operation_id="revokeMySession")
async def revoke_session(session_id: str, request: Request, auth: CurrentUser, db: Db) -> Done:
    try:
        target = decode_public_id("ses", session_id)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", "Session not found.") from None
    async with scoped_session(db, user_id=auth.user.id) as session:
        row = await session.get(UserSession, target)
        if row is None:
            raise APIError(404, "not_found", "Session not found.")
        await session.delete(row)
        await record(
            session,
            "user.session_revoked",
            organization_id=None,
            actor_user_id=auth.user.id,
            subject=session_id,
            ip=client_ip(request),
        )
    return Done()


# --- two-factor authentication -----------------------------------------------------------------


class TotpSetupIn(BaseModel):
    password: str | None = Field(default=None, max_length=1024)


class TotpSetupOut(BaseModel):
    secret: str
    otpauth_uri: str


@router.post("/totp/setup", operation_id="setupTotp")
async def setup_totp(body: TotpSetupIn, request: Request, auth: CurrentUser, db: Db) -> TotpSetupOut:
    """Start enrolment: a new secret (stored encrypted) to scan; 2FA stays off until confirmed."""
    user = await _load(db, auth)
    if user.totp_enabled_at is not None:
        raise APIError(409, "totp_already_enabled", "Two-factor authentication is already on.")
    _require_password(user, body.password)
    secret = totp.new_secret()
    async with scoped_session(db, user_id=auth.user.id) as session:
        fresh = await session.get(User, auth.user.id)
        assert fresh is not None
        fresh.totp_secret_enc = _keyring(request).encrypt(secret.encode(), context=totp.totp_context(fresh.id))
        fresh.totp_last_step = None
    return TotpSetupOut(secret=secret, otpauth_uri=totp.provisioning_uri(secret, user.email))


class TotpCodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=16)


class RecoveryCodesOut(BaseModel):
    recovery_codes: list[str]


@router.post("/totp/enable", operation_id="enableTotp")
async def enable_totp(body: TotpCodeIn, request: Request, auth: CurrentUser, db: Db) -> RecoveryCodesOut:
    """Confirm enrolment with a code from the app; returns one-time recovery codes (shown once)."""
    codes = totp.new_recovery_codes()
    async with scoped_session(db, user_id=auth.user.id) as session:
        user = await session.get(User, auth.user.id)
        assert user is not None
        if user.totp_enabled_at is not None:
            raise APIError(409, "totp_already_enabled", "Two-factor authentication is already on.")
        if user.totp_secret_enc is None:
            raise APIError(400, "totp_not_set_up", "Start two-factor setup first.")
        if verify_second_factor(user, _keyring(request), code=body.code, recovery_code=None) is None:
            raise APIError(400, "invalid_totp", "That code didn't work. Check the time on your phone and try again.")
        user.totp_enabled_at = clock.utcnow()
        user.recovery_code_hashes = [totp.hash_recovery_code(code) for code in codes]
        await record(session, "user.totp_enabled", organization_id=None, actor_user_id=user.id, ip=client_ip(request))
    return RecoveryCodesOut(recovery_codes=codes)


class TotpDisableIn(BaseModel):
    code: str | None = Field(default=None, max_length=16)
    recovery_code: str | None = Field(default=None, max_length=32)
    password: str | None = Field(default=None, max_length=1024)


@router.post("/totp/disable", operation_id="disableTotp")
async def disable_totp(body: TotpDisableIn, request: Request, auth: CurrentUser, db: Db) -> Done:
    async with scoped_session(db, user_id=auth.user.id) as session:
        user = await session.get(User, auth.user.id)
        assert user is not None
        if user.totp_enabled_at is None:
            raise APIError(409, "totp_not_enabled", "Two-factor authentication is off.")
        _require_password(user, body.password)
        if verify_second_factor(user, _keyring(request), code=body.code, recovery_code=body.recovery_code) is None:
            raise APIError(400, "invalid_totp", "That code didn't work.")
        user.totp_enabled_at = None
        user.totp_secret_enc = None
        user.totp_last_step = None
        user.recovery_code_hashes = []
        await record(session, "user.totp_disabled", organization_id=None, actor_user_id=user.id, ip=client_ip(request))
    return Done()


@router.post("/totp/recovery-codes", operation_id="regenerateRecoveryCodes")
async def regenerate_recovery_codes(body: TotpCodeIn, request: Request, auth: CurrentUser, db: Db) -> RecoveryCodesOut:
    codes = totp.new_recovery_codes()
    async with scoped_session(db, user_id=auth.user.id) as session:
        user = await session.get(User, auth.user.id)
        assert user is not None
        if user.totp_enabled_at is None:
            raise APIError(409, "totp_not_enabled", "Two-factor authentication is off.")
        if verify_second_factor(user, _keyring(request), code=body.code, recovery_code=None) is None:
            raise APIError(400, "invalid_totp", "That code didn't work.")
        user.recovery_code_hashes = [totp.hash_recovery_code(code) for code in codes]
        await record(
            session,
            "user.recovery_codes_regenerated",
            organization_id=None,
            actor_user_id=user.id,
            ip=client_ip(request),
        )
    return RecoveryCodesOut(recovery_codes=codes)
