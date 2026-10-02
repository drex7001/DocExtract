"""SAML single sign-on (ee/, feature `sso`, D-041): the organization's settings, the service-provider endpoints and
the enforcement guard.

- `/api/internal/org/sso` (owners and admins, `security:manage`): the identity provider (pasted metadata, or entity
  id + SSO URL + certificates), attribute names, the role new members get (also used by SCIM), enforcement. The
  service-provider details to give the identity provider are in the response.
- `/api/internal/auth/sso/discover` (anyone, rate-limited): an email address → where to sign in, when its domain is
  verified by an organization with SAML on.
- `/saml/<org>/metadata`, `/saml/<org>/login`, `/saml/<org>/acs`: SP metadata, the redirect to the identity provider
  (request id in a SameSite=None cookie: the IdP posts back cross-site), and the assertion consumer service.

At the ACS a verified assertion signs in the account its subject is linked to (`user_identities`, provider
`saml:<org>`), else the account with its email — only on a verified domain of the organization — else a new account;
a new member gets the default role. Two-factor accounts still enter their code. Enforcement: members whose email is on
a verified domain must use SAML (password and OIDC sign-ins refused) — the organization's owners keep their password
as a break-glass.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip, ip_rate_limit
from docextract.auth.guards import LoginRefusal
from docextract.auth.models import User, UserIdentity
from docextract.auth.oidc_routes import safe_next
from docextract.auth.permissions import Permission, Role
from docextract.auth.routes import MFA_TTL, mfa_signer
from docextract.auth.service import start_session
from docextract.auth.sessions import MFA_COOKIE, set_short_cookie
from docextract.billing.entitlements import entitlements
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import scoped_session, tenant_session
from docextract.edition import ee_feature_enabled
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id, uuid7
from docextract.logs import get_logger
from docextract.orgs.models import CustomRole, Membership, Organization
from docextract.orgs.roles import CustomRoleRef, load_custom_role, role_ref
from docextract.security.tokens import BadSignatureError, Signer
from docextract_ee.domains.routes import identity_feature
from docextract_ee.domains.service import email_domain, owner_of, verified_domains
from docextract_ee.models import ASSIGNABLE_ROLES, SamlAssertion, SsoSettings
from docextract_ee.provisioning import default_role, ensure_membership, find_or_create_user
from docextract_ee.sso_saml import protocol
from docextract_ee.sso_saml.protocol import SamlError

log = get_logger("docextract_ee.saml")

settings_router = APIRouter(prefix="/org/sso", tags=["enterprise"])
discovery_router = APIRouter(prefix="/auth/sso", tags=["auth"])
public_router = APIRouter(prefix="/saml", include_in_schema=False)

SAML_COOKIE = "__Host-dx_saml"
REQUEST_TTL = timedelta(minutes=10)
AssignableRole = Literal["admin", "developer", "reviewer", "custom"]


def _signer(settings: Settings) -> Signer:
    return Signer(settings.secret_key.get_secret_value(), "saml-request")


def provider_key(org_id: uuid.UUID) -> str:
    """`user_identities.provider` for the organization's IdP (≤ 32 characters)."""
    return f"saml:{encode_public_id('org', org_id)[4:]}"


def sp_urls(settings: Settings, org_id: uuid.UUID) -> dict[str, str]:
    base = f"{settings.public_origin}/saml/{encode_public_id('org', org_id)}"
    return {
        "entity_id": f"{base}/metadata",
        "acs_url": f"{base}/acs",
        "metadata_url": f"{base}/metadata",
        "login_url": f"{base}/login",
    }


# ---- settings ------------------------------------------------------------------------------------------------


Manager = Annotated[OrgContext, Depends(identity_feature(Permission.SECURITY_MANAGE))]


class CertificateOut(BaseModel):
    subject: str
    not_after: datetime
    sha256: str


class ServiceProviderOut(BaseModel):
    entity_id: str
    acs_url: str
    metadata_url: str
    login_url: str


class SsoOut(BaseModel):
    saml_enabled: bool
    idp_entity_id: str | None
    idp_sso_url: str | None
    certificates: list[CertificateOut]
    email_attribute: str | None
    name_attribute: str | None
    default_role: AssignableRole
    default_custom_role: CustomRoleRef | None
    enforce_sso: bool
    verified_domains: list[str]
    service_provider: ServiceProviderOut
    sso_available: bool = Field(description="The plan or licence includes SAML (`sso`).")


class SsoIn(BaseModel):
    saml_enabled: bool | None = None
    metadata_xml: str | None = Field(
        default=None, max_length=200_000, description="The IdP's metadata (fills the rest)."
    )
    idp_entity_id: str | None = Field(default=None, max_length=1024)
    idp_sso_url: str | None = Field(default=None, max_length=2048)
    idp_certificates: list[str] | None = Field(default=None, max_length=4)
    email_attribute: str | None = Field(default=None, max_length=255)
    name_attribute: str | None = Field(default=None, max_length=255)
    default_role: AssignableRole | None = None
    default_custom_role_id: str | None = None
    enforce_sso: bool | None = None


def _certificate(pem: str) -> CertificateOut:
    cert = x509.load_pem_x509_certificate(pem.encode())
    return CertificateOut(
        subject=cert.subject.rfc4514_string(),
        not_after=cert.not_valid_after_utc,
        sha256=cert.fingerprint(hashes.SHA256()).hex(":"),
    )


async def _row(session: AsyncSession, org_id: uuid.UUID, *, lock: bool = False) -> SsoSettings | None:
    query = select(SsoSettings).where(SsoSettings.organization_id == org_id)
    return (await session.execute(query.with_for_update() if lock else query)).scalar_one_or_none()


async def _out(session: AsyncSession, org_id: uuid.UUID, settings: Settings) -> SsoOut:
    row = await _row(session, org_id)
    custom = None
    if row is not None and row.default_custom_role_id is not None:
        role = await session.get(CustomRole, row.default_custom_role_id)
        custom = role_ref(role.id, role.name) if role else None
    return SsoOut(
        saml_enabled=bool(row and row.saml_enabled),
        idp_entity_id=row.idp_entity_id if row else None,
        idp_sso_url=row.idp_sso_url if row else None,
        certificates=[_certificate(pem) for pem in (row.idp_certificates if row else [])],
        email_attribute=row.email_attribute if row else None,
        name_attribute=row.name_attribute if row else None,
        default_role=row.default_role if row else "reviewer",  # type: ignore[arg-type]
        default_custom_role=custom,
        enforce_sso=bool(row and row.enforce_sso),
        verified_domains=sorted(await verified_domains(session, org_id)),
        service_provider=ServiceProviderOut(**sp_urls(settings, org_id)),
        sso_available=ee_feature_enabled("sso") and (await entitlements(session, settings, org_id)).has("sso"),
    )


@settings_router.get("", operation_id="getSso")
async def get_sso(request: Request, org: Manager) -> SsoOut:
    async with org.session() as session:
        return await _out(session, org.org_id, request.app.state.settings)


@settings_router.put("", operation_id="updateSso")
async def update_sso(body: SsoIn, request: Request, org: Manager) -> SsoOut:
    settings: Settings = request.app.state.settings
    saml_fields = set(SsoIn.model_fields) - {"default_role", "default_custom_role_id"}
    changed = body.model_dump(exclude_unset=True)
    async with org.session() as session:
        ent = await entitlements(session, settings, org.org_id)
        if saml_fields & changed.keys():
            ent.require("sso")
        row = await _row(session, org.org_id, lock=True)
        if row is None:
            row = SsoSettings(id=uuid7(), organization_id=org.org_id)
            session.add(row)
        try:
            if body.metadata_xml:
                metadata = protocol.parse_idp_metadata(body.metadata_xml.encode())
                row.idp_entity_id, row.idp_sso_url = metadata.entity_id, metadata.sso_url
                row.idp_certificates = list(metadata.certificates)
            if body.idp_entity_id is not None:
                row.idp_entity_id = body.idp_entity_id.strip() or None
            if body.idp_sso_url is not None:
                if body.idp_sso_url and not body.idp_sso_url.startswith("https://"):
                    raise SamlError("saml_metadata_invalid", "the SSO URL must be https://")
                row.idp_sso_url = body.idp_sso_url.strip() or None
            if body.idp_certificates is not None:
                row.idp_certificates = [protocol.normalize_certificate(cert) for cert in body.idp_certificates]
        except SamlError as exc:
            raise APIError(400, exc.code, str(exc)) from None
        if "email_attribute" in changed:
            row.email_attribute = (body.email_attribute or "").strip() or None
        if "name_attribute" in changed:
            row.name_attribute = (body.name_attribute or "").strip() or None
        if body.default_role is not None:
            if body.default_role == "custom":
                ent.require("custom_roles")
                if body.default_custom_role_id is None:
                    raise APIError(400, "invalid_request", "Choose the custom role.", field="default_custom_role_id")
                row.default_custom_role_id = (
                    await load_custom_role(session, org.org_id, body.default_custom_role_id)
                ).id
            else:
                row.default_custom_role_id = None
            row.default_role = body.default_role
        if body.saml_enabled is not None:
            row.saml_enabled = body.saml_enabled
        if body.enforce_sso is not None:
            row.enforce_sso = body.enforce_sso
        if row.saml_enabled:
            if not (row.idp_entity_id and row.idp_sso_url and row.idp_certificates):
                raise APIError(409, "sso_incomplete", "Add the identity provider (metadata) before turning SAML on.")
            if not await verified_domains(session, org.org_id):
                raise APIError(409, "domain_required", "Verify at least one email domain before turning SAML on.")
        if row.enforce_sso and not row.saml_enabled:
            raise APIError(409, "invalid_request", "Turn SAML on before enforcing it.", field="enforce_sso")
        row.updated_at = clock.utcnow()
        await session.flush()
        await record(
            session,
            "sso.updated",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            meta={key: value for key, value in changed.items() if key != "metadata_xml"}
            | ({"metadata": "imported"} if body.metadata_xml else {}),
            ip=client_ip(request),
        )
        return await _out(session, org.org_id, settings)


# ---- discovery -----------------------------------------------------------------------------------------------


class DiscoverIn(BaseModel):
    email: str = Field(max_length=320)


class DiscoverOut(BaseModel):
    redirect: str


async def _enabled_settings(db: Database, settings: Settings, org_id: uuid.UUID) -> SsoSettings | None:
    """The organization's SSO settings when SAML is on and its plan (or the licence) includes it."""
    if not ee_feature_enabled("sso"):
        return None
    async with tenant_session(db, org_id) as session:
        row = await _row(session, org_id)
        ent = await entitlements(session, settings, org_id) if row is not None else None
    if row is None or not row.saml_enabled or ent is None or not ent.has("sso"):
        return None
    return row


@discovery_router.post("/discover", operation_id="discoverSso", dependencies=[Depends(ip_rate_limit("auth"))])
async def discover_sso(body: DiscoverIn, request: Request) -> DiscoverOut:
    """Where an email address signs in with SAML (404 `sso_not_configured` when its domain has none)."""
    db: Database = request.app.state.db
    async with db.sessionmaker() as session:
        org_id = await owner_of(session, email_domain(body.email))
    if org_id is None or await _enabled_settings(db, request.app.state.settings, org_id) is None:
        raise APIError(404, "sso_not_configured", "Single sign-on isn't set up for that email domain.")
    return DiscoverOut(redirect=f"/saml/{encode_public_id('org', org_id)}/login")


# ---- the service provider ------------------------------------------------------------------------------------


def _org(public_id: str) -> uuid.UUID:
    try:
        return decode_public_id("org", public_id)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", "Not found.") from None


def _to_login(fragment: str) -> RedirectResponse:
    response = RedirectResponse(f"/login#{fragment}", status_code=303)
    response.delete_cookie(SAML_COOKIE, path="/", secure=True, httponly=True, samesite="none")
    return response


@public_router.get("/{org_public_id}/metadata")
async def sp_metadata(org_public_id: str, request: Request) -> Response:
    org_id = _org(org_public_id)
    urls = sp_urls(request.app.state.settings, org_id)
    return Response(protocol.sp_metadata(urls["entity_id"], urls["acs_url"]), media_type="application/samlmetadata+xml")


@public_router.get("/{org_public_id}/login", dependencies=[Depends(ip_rate_limit("auth"))])
async def saml_login(
    org_public_id: str,
    request: Request,
    next_path: Annotated[str | None, Query(alias="next", max_length=2000)] = None,
) -> Response:
    settings: Settings = request.app.state.settings
    org_id = _org(org_public_id)
    row = await _enabled_settings(request.app.state.db, settings, org_id)
    if row is None or row.idp_sso_url is None:
        return _to_login("error=sso_not_configured")
    urls = sp_urls(settings, org_id)
    request_id = f"_dx{secrets.token_hex(20)}"
    xml = protocol.authn_request(
        request_id=request_id,
        sp_entity_id=urls["entity_id"],
        acs_url=urls["acs_url"],
        destination=row.idp_sso_url,
        now=clock.utcnow(),
    )
    ticket = _signer(settings).sign({"rid": request_id, "org": str(org_id), "next": safe_next(next_path)}, REQUEST_TTL)
    response = RedirectResponse(protocol.redirect_url(row.idp_sso_url, xml), status_code=302)
    # The identity provider posts the answer back from its own site: the cookie must travel cross-site.
    response.set_cookie(
        SAML_COOKIE,
        ticket,
        max_age=int(REQUEST_TTL.total_seconds()),
        path="/",
        secure=True,
        httponly=True,
        samesite="none",
    )
    return response


@public_router.post("/{org_public_id}/acs", dependencies=[Depends(ip_rate_limit("auth"))])
async def saml_acs(
    org_public_id: str,
    request: Request,
    saml_response: Annotated[str, Form(alias="SAMLResponse", max_length=400_000)],
) -> Response:
    settings: Settings = request.app.state.settings
    db: Database = request.app.state.db
    org_id = _org(org_public_id)
    try:
        ticket = _signer(settings).unsign(request.cookies.get(SAML_COOKIE) or "")
    except BadSignatureError:
        return _to_login("error=saml_state")
    if ticket.get("org") != str(org_id):
        return _to_login("error=saml_state")
    row = await _enabled_settings(db, settings, org_id)
    if row is None or row.idp_entity_id is None:
        return _to_login("error=sso_not_configured")
    urls = sp_urls(settings, org_id)
    now = clock.utcnow()
    try:
        assertion = protocol.parse_response(
            saml_response,
            idp_entity_id=row.idp_entity_id,
            certificates=tuple(row.idp_certificates),
            sp_entity_id=urls["entity_id"],
            acs_url=urls["acs_url"],
            request_id=str(ticket.get("rid")),
            now=now,
            email_attribute=row.email_attribute,
            name_attribute=row.name_attribute,
        )
    except SamlError as exc:
        log.warning("saml_response_refused", org_id=str(org_id), code=exc.code, reason=str(exc))
        return _to_login(f"error={exc.code}")
    try:
        user_id = await _sign_in(db, settings, org_id, row, assertion, now, client_ip(request))
    except SamlError as exc:
        log.warning("saml_sign_in_refused", org_id=str(org_id), code=exc.code, reason=str(exc))
        return _to_login(f"error={exc.code}")
    except APIError as exc:  # the plan's member limit
        log.warning("saml_sign_in_refused", org_id=str(org_id), code=exc.code)
        return _to_login(f"error={exc.code}")

    async with scoped_session(db, user_id=user_id) as session:
        user = await session.get(User, user_id)
        assert user is not None
        slug = (await session.execute(select(Organization.slug).where(Organization.id == org_id))).scalar_one()
        destination = str(ticket.get("next") or "/")
        destination = destination if destination != "/" else f"/o/{slug}"
        if user.totp_enabled_at is not None:
            response = _to_login("step=totp")
            set_short_cookie(response, MFA_COOKIE, mfa_signer(settings).sign({"uid": str(user_id)}, MFA_TTL), MFA_TTL)
            return response
        response = RedirectResponse(destination, status_code=303)
        await start_session(session, response, settings, request, user, method="saml")
    response.delete_cookie(SAML_COOKIE, path="/", secure=True, httponly=True, samesite="none")
    return response


async def _sign_in(
    db: Database,
    settings: Settings,
    org_id: uuid.UUID,
    row: SsoSettings,
    assertion: protocol.Assertion,
    now: datetime,
    ip: str | None,
) -> uuid.UUID:
    if assertion.email is None:
        raise SamlError("saml_email_missing", "the assertion carries no email address")
    async with tenant_session(db, org_id) as session:
        if email_domain(assertion.email) not in await verified_domains(session, org_id):
            raise SamlError("sso_domain_not_verified", f"{email_domain(assertion.email)} is not a verified domain")
        # One-time use: a replayed assertion collides with its stored id.
        await session.execute(
            delete(SamlAssertion).where(SamlAssertion.organization_id == org_id, SamlAssertion.expires_at < now)
        )
        session.add(
            SamlAssertion(
                organization_id=org_id,
                assertion_id=assertion.assertion_id[:256],
                expires_at=assertion.expires_at or now + timedelta(minutes=10),
            )
        )
        try:
            await session.flush()
        except IntegrityError:
            raise SamlError("saml_replayed", "this assertion was already used") from None

    provider = provider_key(org_id)
    async with db.sessionmaker() as session:
        linked: object = (
            await session.execute(
                text("SELECT auth_identity_lookup(:p, :s)"), {"p": provider, "s": assertion.name_id[:255]}
            )
        ).scalar_one_or_none()
    user_id: uuid.UUID
    if linked is not None:
        user_id = uuid.UUID(str(linked))
    else:
        user_id = await find_or_create_user(db, assertion.email, assertion.name, via="saml", ip=ip)
        async with scoped_session(db, user_id=user_id) as session:
            session.add(
                UserIdentity(
                    user_id=user_id,
                    provider=provider,
                    subject=assertion.name_id[:255],
                    email=assertion.email,
                    last_login_at=now,
                )
            )
            await record(
                session,
                "user.saml_linked",
                organization_id=None,
                actor_user_id=user_id,
                meta={"organization": encode_public_id("org", org_id)},
                ip=ip,
            )
    async with scoped_session(db, org_id=org_id, user_id=user_id) as session:
        identity = (
            await session.execute(
                select(UserIdentity).where(UserIdentity.provider == provider, UserIdentity.user_id == user_id)
            )
        ).scalar_one_or_none()
        if identity is not None:
            identity.last_login_at, identity.email = now, assertion.email
        role, custom_role_id = await default_role(session, org_id)
        ent = await entitlements(session, settings, org_id)
        await ensure_membership(
            session, org_id, user_id, role=role, custom_role_id=custom_role_id, ent=ent, via="saml", ip=ip
        )
    return user_id


# ---- enforcement ---------------------------------------------------------------------------------------------


async def enforce_sso_guard(db: Database, user_id: uuid.UUID, email: str, method: str) -> LoginRefusal | None:
    """Refuse password / OIDC sign-in for an email on a domain whose organization enforces SAML (owners excepted)."""
    if not ee_feature_enabled("sso"):
        return None
    async with db.sessionmaker() as session:
        org_id = await owner_of(session, email_domain(email))
    if org_id is None:
        return None
    async with scoped_session(db, org_id=org_id, user_id=user_id) as session:
        row = await _row(session, org_id)
        if row is None or not row.saml_enabled or not row.enforce_sso:
            return None
        owner = (
            await session.execute(
                select(Membership.id).where(
                    Membership.organization_id == org_id, Membership.user_id == user_id, Membership.role == Role.OWNER
                )
            )
        ).first()
    if owner is not None:
        return None  # break-glass: the organization's owners keep their password
    return LoginRefusal(
        message="Your organization requires single sign-on. Continue with SSO.",
        sso_url=f"/saml/{encode_public_id('org', org_id)}/login",
    )


__all__ = ["ASSIGNABLE_ROLES", "discovery_router", "enforce_sso_guard", "public_router", "settings_router"]
