"""Sign-up, email verification, login (password + second factor), logout, password reset
(`/api/internal/auth/*`). Responses never reveal whether an email has an account."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from docextract import clock
from docextract.audit.service import record
from docextract.auth import totp
from docextract.auth.deps import (
    app_db,
    app_settings,
    client_ip,
    ip_rate_limit,
    optional_user,
    rate_limited,
)
from docextract.auth.disposable import is_disposable
from docextract.auth.guards import check_login
from docextract.auth.models import User, UserSession, UserToken
from docextract.auth.passwords import check_password_policy, hash_password, verify_password
from docextract.auth.schemas import Accepted, Done, EmailIn, LoginResult, TokenIn, UserOut
from docextract.auth.service import find_user_id_by_email, lookup_user_token, new_user, normalize_email, start_session
from docextract.auth.sessions import (
    CSRF_COOKIE,
    MFA_COOKIE,
    SESSION_COOKIE,
    AuthContext,
    csrf_token_for_session,
    delete_cookie,
    lookup_session,
    revoke_other_sessions,
    set_anonymous_csrf_cookie,
    set_csrf_cookie,
    set_short_cookie,
)
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.errors import APIError
from docextract.ids import uuid7
from docextract.queue.jobqueue import JobQueue, job_for
from docextract.queue.tasks import send_account_exists_email, send_password_reset_email, send_verification_email
from docextract.ratelimit import RateLimiter, hashed_key
from docextract.security.envelope import Keyring
from docextract.security.tokens import BadSignatureError, Signer

router = APIRouter(prefix="/auth", tags=["auth"])

LOGIN_FAILURES_LIMIT = 10
LOGIN_FAILURES_WINDOW_S = 15 * 60
TOTP_FAILURES_LIMIT = 5
TOTP_FAILURES_WINDOW_S = 5 * 60
EMAIL_SEND_LIMIT = 3  # verification / reset emails per address per hour
MFA_TTL = timedelta(minutes=5)

Db = Annotated[Database, Depends(app_db)]
AppSettings = Annotated[Settings, Depends(app_settings)]


def _limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


def _queue(request: Request) -> JobQueue:
    queue: JobQueue = request.app.state.job_queue
    return queue


def mfa_signer(settings: Settings) -> Signer:
    return Signer(settings.secret_key.get_secret_value(), "login-mfa")


# --- session state ------------------------------------------------------------------------------


class SessionState(BaseModel):
    user: UserOut | None
    csrf_token: str


@router.get("/session", operation_id="getSession")
async def get_session(
    request: Request,
    response: Response,
    settings: AppSettings,
    auth: Annotated[AuthContext | None, Depends(optional_user)],
) -> SessionState:
    """Who is signed in, plus the CSRF token for state-changing calls. The SPA calls this first."""
    token = request.cookies.get(SESSION_COOKIE)
    if auth is not None and token:
        csrf = csrf_token_for_session(settings, token)
        if request.cookies.get(CSRF_COOKIE) != csrf:
            set_csrf_cookie(response, csrf)
        return SessionState(user=UserOut.of(auth.user), csrf_token=csrf)
    if token:
        delete_cookie(response, SESSION_COOKIE)  # expired or revoked
    existing = request.cookies.get(CSRF_COOKIE)
    csrf = existing if existing and not token else set_anonymous_csrf_cookie(response)
    return SessionState(user=None, csrf_token=csrf)


# --- registration and email verification --------------------------------------------------------


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)


SIGNUPS_PER_IP_PER_DAY = 10


@router.post("/register", status_code=202, operation_id="register", dependencies=[Depends(ip_rate_limit("auth"))])
async def register(body: RegisterIn, request: Request, db: Db) -> Accepted:
    """Create an account and email a verification link. An existing address gets a notice instead;
    the response is the same either way. Registration creates no organization (onboarding does). With billing,
    one address may sign up `SIGNUPS_PER_IP_PER_DAY` times a day and disposable email domains are refused (the free
    tier's abuse guards, §14.2)."""
    settings: Settings = request.app.state.settings
    email = normalize_email(body.email)
    if settings.billing_enabled:
        if is_disposable(email):
            raise APIError(
                400,
                "disposable_email",
                "Disposable email addresses can't be used to sign up. Use your work or personal address.",
                field="email",
            )
        limiter: RateLimiter = request.app.state.rate_limiter
        daily = await limiter.hit(
            f"ip:signup-day:{client_ip(request) or 'unknown'}", limit=SIGNUPS_PER_IP_PER_DAY, window_s=86_400
        )
        if not daily.allowed:
            raise rate_limited(daily)
    check_password_policy(body.password)
    password_hash = hash_password(body.password)  # always, so timing doesn't reveal existing accounts
    queue = _queue(request)
    async with db.sessionmaker() as session:
        existing = await find_user_id_by_email(session, email)
    if existing is None:
        user_id = uuid7()
        try:
            async with scoped_session(db, user_id=user_id) as session:
                session.add(
                    new_user(user_id, email=email, name=body.name, password_hash=password_hash, verified_at=None)
                )
                await session.flush()
                await record(
                    session, "user.registered", organization_id=None, actor_user_id=user_id, ip=client_ip(request)
                )
                await queue.defer_in_tx(session, job_for(send_verification_email, user_id=str(user_id)))
            return Accepted()
        except IntegrityError:  # registered concurrently
            async with db.sessionmaker() as session:
                existing = await find_user_id_by_email(session, email)
    if existing is not None and await _email_send_allowed(request, "account-exists", email):
        async with scoped_session(db, user_id=existing) as session:
            await queue.defer_in_tx(session, job_for(send_account_exists_email, user_id=str(existing)))
    return Accepted()


async def _email_send_allowed(request: Request, kind: str, email: str) -> bool:
    result = await _limiter(request).hit(hashed_key(f"email:{kind}", email), limit=EMAIL_SEND_LIMIT, window_s=3600)
    return result.allowed


@router.post("/verify-email", operation_id="verifyEmail", dependencies=[Depends(ip_rate_limit("auth"))])
async def verify_email(body: TokenIn, request: Request, db: Db) -> Done:
    async with db.sessionmaker() as session:
        found = await lookup_user_token(session, body.token, "verify_email")
    if found is None:
        raise _invalid_token()
    token_id, user_id = found
    now = clock.utcnow()
    async with scoped_session(db, user_id=user_id) as session:
        token = await session.get(UserToken, token_id)
        user = await session.get(User, user_id)
        if token is None or user is None or token.used_at is not None or token.expires_at <= now:
            raise _invalid_token()
        token.used_at = now
        if user.email_verified_at is None:
            user.email_verified_at = now
            await record(
                session, "user.email_verified", organization_id=None, actor_user_id=user_id, ip=client_ip(request)
            )
    return Done()


@router.post(
    "/verify-email/resend",
    status_code=202,
    operation_id="resendVerification",
    dependencies=[Depends(ip_rate_limit("auth"))],
)
async def resend_verification(body: EmailIn, request: Request, db: Db) -> Accepted:
    email = normalize_email(body.email)
    async with db.sessionmaker() as session:
        user_id = await find_user_id_by_email(session, email)
    if user_id is not None and await _email_send_allowed(request, "verify", email):
        async with scoped_session(db, user_id=user_id) as session:
            await _queue(request).defer_in_tx(session, job_for(send_verification_email, user_id=str(user_id)))
    return Accepted()


def _invalid_token() -> APIError:
    return APIError(400, "invalid_token", "This link is invalid or has expired. Request a new one.")


# --- login ------------------------------------------------------------------------------------------


class LoginIn(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=1024)


@router.post("/login", operation_id="login", dependencies=[Depends(ip_rate_limit("auth"))])
async def login(body: LoginIn, request: Request, response: Response, db: Db, settings: AppSettings) -> LoginResult:
    email = normalize_email(body.email)
    limiter = _limiter(request)
    failures_key = hashed_key("login-fail", email)
    failures = await limiter.peek(failures_key, limit=LOGIN_FAILURES_LIMIT, window_s=LOGIN_FAILURES_WINDOW_S)
    if not failures.allowed:
        raise rate_limited(failures)

    async with db.sessionmaker() as session:
        user_id = await find_user_id_by_email(session, email)
    user: User | None = None
    if user_id is not None:
        async with scoped_session(db, user_id=user_id) as session:
            user = await session.get(User, user_id)
    matches, needs_rehash = verify_password(user.password_hash if user else None, body.password)
    if user is None or not matches:
        await limiter.hit(failures_key, limit=LOGIN_FAILURES_LIMIT, window_s=LOGIN_FAILURES_WINDOW_S)
        if user is not None:
            async with scoped_session(db, user_id=user.id) as session:
                await record(
                    session, "user.login_failed", organization_id=None, actor_user_id=user.id, ip=client_ip(request)
                )
        raise APIError(401, "invalid_credentials", "Incorrect email or password.")
    await limiter.reset(failures_key)
    if user.email_verified_at is None:
        raise APIError(403, "email_not_verified", "Confirm your email address first. Check your inbox for the link.")
    refusal = await check_login(request, user.id, user.email, "password")
    if refusal is not None:
        raise APIError(403, "sso_required", refusal.message, sso_url=refusal.sso_url)

    if user.totp_enabled_at is not None:
        ticket = mfa_signer(settings).sign({"uid": str(user.id), "rehash": needs_rehash}, MFA_TTL)
        set_short_cookie(response, MFA_COOKIE, ticket, MFA_TTL)
        return LoginResult(status="totp_required")

    async with scoped_session(db, user_id=user.id) as session:
        fresh = await session.get(User, user.id)
        assert fresh is not None
        if needs_rehash:
            fresh.password_hash = hash_password(body.password)
        auth_user = await start_session(session, response, settings, request, fresh, method="password")
    delete_cookie(response, MFA_COOKIE)
    return LoginResult(status="ok", user=UserOut.of(auth_user))


class TotpLoginIn(BaseModel):
    code: str | None = Field(default=None, max_length=16)
    recovery_code: str | None = Field(default=None, max_length=32)


@router.post("/login/totp", operation_id="loginTotp", dependencies=[Depends(ip_rate_limit("auth"))])
async def login_totp(
    body: TotpLoginIn, request: Request, response: Response, db: Db, settings: AppSettings
) -> LoginResult:
    """Second step of a login for accounts with 2FA: a TOTP code or a one-time recovery code."""
    ticket = request.cookies.get(MFA_COOKIE)
    try:
        claims = mfa_signer(settings).unsign(ticket or "")
        user_id = uuid.UUID(str(claims["uid"]))
    except (BadSignatureError, KeyError, ValueError):
        raise APIError(
            401, "login_expired", "Your sign-in took too long. Enter your email and password again."
        ) from None

    limiter = _limiter(request)
    failures_key = f"totp-fail:{user_id}"
    failures = await limiter.peek(failures_key, limit=TOTP_FAILURES_LIMIT, window_s=TOTP_FAILURES_WINDOW_S)
    if not failures.allowed:
        raise rate_limited(failures)

    keyring: Keyring = request.app.state.keyring
    async with scoped_session(db, user_id=user_id) as session:
        user = await session.get(User, user_id)
        if user is None or user.totp_enabled_at is None or user.totp_secret_enc is None:
            raise APIError(401, "login_expired", "Your sign-in took too long. Enter your email and password again.")
        verified_with = verify_second_factor(user, keyring, code=body.code, recovery_code=body.recovery_code)
        if verified_with is None:
            await record(
                session, "user.totp_failed", organization_id=None, actor_user_id=user_id, ip=client_ip(request)
            )
        else:
            auth_user = await start_session(
                session, response, settings, request, user, method=f"password+{verified_with}"
            )
    if verified_with is None:
        await limiter.hit(failures_key, limit=TOTP_FAILURES_LIMIT, window_s=TOTP_FAILURES_WINDOW_S)
        raise APIError(401, "invalid_totp", "That code didn't work. Check your authenticator app and try again.")
    await limiter.reset(failures_key)
    delete_cookie(response, MFA_COOKIE)
    return LoginResult(status="ok", user=UserOut.of(auth_user))


def verify_second_factor(user: User, keyring: Keyring, *, code: str | None, recovery_code: str | None) -> str | None:
    """Check a TOTP code (advancing the replay window) or consume a recovery code. Mutates `user`;
    returns "totp" / "recovery_code", or None if neither matched."""
    if code and user.totp_secret_enc is not None:
        secret = keyring.decrypt(user.totp_secret_enc, context=totp.totp_context(user.id)).decode()
        step = totp.matching_step(secret, code, now=clock.utcnow(), last_step=user.totp_last_step)
        if step is not None:
            user.totp_last_step = step
            return "totp"
    if recovery_code:
        hashed = totp.hash_recovery_code(recovery_code)
        if hashed in user.recovery_code_hashes:
            user.recovery_code_hashes = [h for h in user.recovery_code_hashes if h != hashed]
            return "recovery_code"
    return None


@router.post("/logout", operation_id="logout")
async def logout(request: Request, response: Response, db: Db) -> Done:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        async with db.sessionmaker() as session:
            found = await lookup_session(session, token)
        if found is not None:
            session_id, user_id = found
            async with scoped_session(db, user_id=user_id) as session:
                row = await session.get(UserSession, session_id)
                if row is not None:
                    await session.delete(row)
                await record(session, "user.logout", organization_id=None, actor_user_id=user_id, ip=client_ip(request))
    delete_cookie(response, SESSION_COOKIE)
    set_anonymous_csrf_cookie(response)
    return Done()


# --- password reset ------------------------------------------------------------------------------


@router.post(
    "/password/forgot", status_code=202, operation_id="forgotPassword", dependencies=[Depends(ip_rate_limit("auth"))]
)
async def forgot_password(body: EmailIn, request: Request, db: Db) -> Accepted:
    email = normalize_email(body.email)
    async with db.sessionmaker() as session:
        user_id = await find_user_id_by_email(session, email)
    if user_id is not None and await _email_send_allowed(request, "reset", email):
        async with scoped_session(db, user_id=user_id) as session:
            await _queue(request).defer_in_tx(session, job_for(send_password_reset_email, user_id=str(user_id)))
    return Accepted()


class ResetPasswordIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    password: str = Field(max_length=1024)


@router.post("/password/reset", operation_id="resetPassword", dependencies=[Depends(ip_rate_limit("auth"))])
async def reset_password(body: ResetPasswordIn, request: Request, db: Db) -> Done:
    """Set a new password from an emailed link. Signs out every session; proves the email address."""
    check_password_policy(body.password)
    async with db.sessionmaker() as session:
        found = await lookup_user_token(session, body.token, "reset_password")
    if found is None:
        raise _invalid_token()
    token_id, user_id = found
    now = clock.utcnow()
    async with scoped_session(db, user_id=user_id) as session:
        token = await session.get(UserToken, token_id)
        user = await session.get(User, user_id)
        if token is None or user is None or token.used_at is not None or token.expires_at <= now:
            raise _invalid_token()
        user.password_hash = hash_password(body.password)
        user.password_changed_at = now
        user.email_verified_at = user.email_verified_at or now
        await session.execute(
            update(UserToken)
            .where(UserToken.user_id == user_id, UserToken.purpose == "reset_password", UserToken.used_at.is_(None))
            .values(used_at=now)
        )
        await revoke_other_sessions(session, user_id, keep=None)
        await record(session, "user.password_reset", organization_id=None, actor_user_id=user_id, ip=client_ip(request))
    return Done()
