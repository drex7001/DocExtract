"""OIDC browser redirects (`/api/internal/auth/oidc/{provider}/start|callback`). Both are top-level
navigations, not fetches: they answer with 302 redirects and report errors to `/login#error=<code>`."""

from __future__ import annotations

import hmac
import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from starlette.responses import RedirectResponse, Response

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import app_db, app_settings, client_ip, ip_rate_limit
from docextract.auth.guards import check_login
from docextract.auth.models import User, UserIdentity
from docextract.auth.oidc import OIDCClient, OIDCError, OIDCIdentity, OIDCProvider, configured_providers
from docextract.auth.routes import MFA_TTL, mfa_signer
from docextract.auth.service import find_user_id_by_email, new_user, start_session
from docextract.auth.sessions import MFA_COOKIE, OIDC_COOKIE, delete_cookie, set_short_cookie
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.errors import APIError
from docextract.ids import uuid7
from docextract.logs import get_logger
from docextract.queue.jobqueue import JobQueue, job_for
from docextract.queue.tasks import send_verification_email
from docextract.security.tokens import BadSignatureError, Signer

router = APIRouter(prefix="/auth/oidc", tags=["auth"])
log = get_logger("docextract.oidc")

STATE_TTL = timedelta(minutes=10)
Db = Annotated[Database, Depends(app_db)]
AppSettings = Annotated[Settings, Depends(app_settings)]


def _provider(settings: Settings, provider_id: str) -> OIDCProvider:
    provider = configured_providers(settings).get(provider_id)
    if provider is None:
        raise APIError(404, "not_found", "Unknown sign-in provider.")
    return provider


def _client(request: Request) -> OIDCClient:
    client: OIDCClient = request.app.state.oidc
    return client


def _signer(settings: Settings) -> Signer:
    return Signer(settings.secret_key.get_secret_value(), "oidc-state")


def _redirect_uri(settings: Settings, provider: OIDCProvider) -> str:
    return f"{settings.public_origin}/api/internal/auth/oidc/{provider.id}/callback"


def safe_next(value: str | None) -> str:
    """Only same-site paths; anything else (absolute, protocol-relative, backslashes) goes to `/`."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value or "\n" in value:
        return "/"
    return value


def _to_login(fragment: str) -> RedirectResponse:
    return RedirectResponse(f"/login#{fragment}", status_code=302)


@router.get("/{provider_id}/start", operation_id="oidcStart", dependencies=[Depends(ip_rate_limit("auth"))])
async def oidc_start(
    provider_id: str,
    request: Request,
    settings: AppSettings,
    next_path: Annotated[str | None, Query(alias="next", max_length=2000)] = None,
) -> Response:
    """Redirect the browser to the provider's sign-in page."""
    provider = _provider(settings, provider_id)
    try:
        auth_request = await _client(request).authorization_request(provider, _redirect_uri(settings, provider))
    except OIDCError as exc:
        log.warning("oidc_start_failed", provider=provider.id, error=str(exc))
        return _to_login(f"error={exc.code}")
    ticket = _signer(settings).sign(
        {
            "p": provider.id,
            "s": auth_request.state,
            "n": auth_request.nonce,
            "v": auth_request.code_verifier,
            "next": safe_next(next_path),
        },
        STATE_TTL,
    )
    response = RedirectResponse(auth_request.url, status_code=302)
    set_short_cookie(response, OIDC_COOKIE, ticket, STATE_TTL)
    return response


@router.get("/{provider_id}/callback", operation_id="oidcCallback", dependencies=[Depends(ip_rate_limit("auth"))])
async def oidc_callback(
    provider_id: str,
    request: Request,
    db: Db,
    settings: AppSettings,
    code: Annotated[str | None, Query(max_length=4096)] = None,
    state: Annotated[str | None, Query(max_length=512)] = None,
    error: Annotated[str | None, Query(max_length=200)] = None,
) -> Response:
    """The provider sends the browser back here with an authorization code."""
    provider = _provider(settings, provider_id)
    try:
        ticket = _signer(settings).unsign(request.cookies.get(OIDC_COOKIE) or "")
    except BadSignatureError:
        return _finish(_to_login("error=oidc_state"))
    if error:
        return _finish(_to_login("error=oidc_cancelled" if error == "access_denied" else "error=oidc_failed"))
    if (
        ticket.get("p") != provider.id
        or not state
        or not code
        or not hmac.compare_digest(str(ticket.get("s", "")).encode(), state.encode())
    ):
        return _finish(_to_login("error=oidc_state"))
    try:
        identity = await _client(request).exchange_code(
            provider,
            code=code,
            redirect_uri=_redirect_uri(settings, provider),
            code_verifier=str(ticket["v"]),
            nonce=str(ticket["n"]),
        )
        user_id = await _resolve_user(db, request, provider, identity)
    except OIDCError as exc:
        log.warning("oidc_callback_failed", provider=provider.id, code=exc.code, error=str(exc))
        return _finish(_to_login(f"error={exc.code}"))

    async with scoped_session(db, user_id=user_id) as session:
        user = await session.get(User, user_id)
        assert user is not None
        email = user.email
    if await check_login(request, user_id, email, f"oidc:{provider.id}") is not None:
        return _finish(_to_login("error=sso_required"))
    async with scoped_session(db, user_id=user_id) as session:
        user = await session.get(User, user_id)
        assert user is not None
        if user.email_verified_at is None:
            return _finish(_to_login("notice=verify_email"))
        if user.totp_enabled_at is not None:
            response = _to_login("step=totp")
            set_short_cookie(response, MFA_COOKIE, mfa_signer(settings).sign({"uid": str(user_id)}, MFA_TTL), MFA_TTL)
            return _finish(response)
        response = RedirectResponse(safe_next(str(ticket.get("next") or "/")), status_code=302)
        await start_session(session, response, settings, request, user, method=f"oidc:{provider.id}")
    return _finish(response)


def _finish(response: Response) -> Response:
    delete_cookie(response, OIDC_COOKIE)
    return response


async def _resolve_user(db: Database, request: Request, provider: OIDCProvider, identity: OIDCIdentity) -> uuid.UUID:
    """Existing link → that user. Else a verified email of an existing account → link it. Else a new
    account (verified only if the provider verified the email; otherwise a verification email)."""
    now = clock.utcnow()
    ip = client_ip(request)
    async with db.sessionmaker() as session:
        linked: uuid.UUID | None = (
            await session.execute(
                text("SELECT auth_identity_lookup(:p, :s)"),
                {"p": provider.id, "s": identity.subject},
            )
        ).scalar_one()
    if linked is not None:
        async with scoped_session(db, user_id=linked) as session:
            row = (
                await session.execute(
                    select(UserIdentity).where(
                        UserIdentity.provider == provider.id, UserIdentity.subject == identity.subject
                    )
                )
            ).scalar_one()
            row.last_login_at = now
            row.email = identity.email
        user_id: uuid.UUID = linked
        return user_id

    if identity.email is None:
        raise OIDCError("oidc_email_missing", "the provider shared no email address")
    async with db.sessionmaker() as session:
        existing = await find_user_id_by_email(session, identity.email)
    if existing is not None:
        if not identity.email_verified:
            raise OIDCError("oidc_account_exists", "unverified email matches an existing account")
        async with scoped_session(db, user_id=existing) as session:
            session.add(
                UserIdentity(
                    user_id=existing,
                    provider=provider.id,
                    subject=identity.subject,
                    email=identity.email,
                    last_login_at=now,
                )
            )
            user = await session.get(User, existing)
            if user is not None and user.email_verified_at is None:
                user.email_verified_at = now
            await record(
                session,
                "user.oidc_linked",
                organization_id=None,
                actor_user_id=existing,
                meta={"provider": provider.id},
                ip=ip,
            )
        return existing

    new_id = uuid7()
    try:
        await _create_oidc_user(db, request, provider, identity, new_id, ip)
    except IntegrityError as exc:  # the same email registered concurrently
        raise OIDCError("oidc_account_exists", "account created concurrently") from exc
    return new_id


async def _create_oidc_user(
    db: Database, request: Request, provider: OIDCProvider, identity: OIDCIdentity, new_id: uuid.UUID, ip: str | None
) -> None:
    assert identity.email is not None
    now = clock.utcnow()
    async with scoped_session(db, user_id=new_id) as session:
        session.add(
            new_user(
                new_id,
                email=identity.email,
                name=identity.name or identity.email.split("@", 1)[0],
                password_hash=None,
                verified_at=now if identity.email_verified else None,
            )
        )
        await session.flush()
        session.add(
            UserIdentity(
                user_id=new_id, provider=provider.id, subject=identity.subject, email=identity.email, last_login_at=now
            )
        )
        await record(
            session, "user.registered", organization_id=None, actor_user_id=new_id, meta={"via": provider.id}, ip=ip
        )
        if not identity.email_verified:
            queue: JobQueue = request.app.state.job_queue
            await queue.defer_in_tx(session, job_for(send_verification_email, user_id=str(new_id)))
