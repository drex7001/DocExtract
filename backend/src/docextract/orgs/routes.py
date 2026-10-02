"""Organizations, members and invitations (`/api/internal/orgs`, `/api/internal/org/*`,
`/api/internal/invitations/*`). The current organization comes from the `X-DocExtract-Org` header."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import (
    CurrentUser,
    OrgContext,
    app_db,
    app_settings,
    client_ip,
    ip_rate_limit,
    require_permission,
)
from docextract.auth.emails import INVITATION_TTL
from docextract.auth.models import User
from docextract.auth.passwords import check_password_policy, hash_password
from docextract.auth.permissions import Permission, Role, can_grant
from docextract.auth.schemas import Done, TokenIn, UserOut
from docextract.auth.service import find_user_id_by_email, new_user, normalize_email, start_session, user_public_id
from docextract.billing import ledger
from docextract.billing.entitlements import Entitlements, entitlements
from docextract.billing.internal_routes import EntitlementsOut, entitlements_out
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import scoped_session, tenant_session
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id, uuid7
from docextract.orgs.models import Invitation, Membership, Organization
from docextract.orgs.roles import CustomRoleRef, held_permissions, resolve_grant, role_names, role_ref
from docextract.orgs.service import (
    create_organization,
    ensure_no_other_free_org,
    ensure_not_last_owner,
    seats_used,
    validate_slug,
)
from docextract.queue.jobqueue import JobQueue, job_for
from docextract.queue.tasks import send_invitation_email
from docextract.security.tokens import token_hash

router = APIRouter(tags=["organizations"])

Db = Annotated[Database, Depends(app_db)]
AppSettings = Annotated[Settings, Depends(app_settings)]
OrgReader = Annotated[OrgContext, Depends(require_permission(Permission.ORG_READ))]
# Reading the organization and leaving it work before enrolling in a required 2FA (the SPA explains what to do).
OrgReaderNo2FA = Annotated[OrgContext, Depends(require_permission(Permission.ORG_READ, allow_without_two_factor=True))]
OrgAdmin = Annotated[OrgContext, Depends(require_permission(Permission.ORG_UPDATE))]
MemberManager = Annotated[OrgContext, Depends(require_permission(Permission.MEMBERS_MANAGE))]


def _queue(request: Request) -> JobQueue:
    queue: JobQueue = request.app.state.job_queue
    return queue


def _decode(prefix: str, public_id: str, what: str) -> uuid.UUID:
    try:
        return decode_public_id(prefix, public_id)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", f"{what} not found.") from None


# --- organizations -----------------------------------------------------------------------------


class OrgOut(BaseModel):
    id: str
    slug: str
    name: str
    role: Role


class CurrentOrgOut(OrgOut):
    custom_role: CustomRoleRef | None = Field(default=None, description="The custom role, when `role` is `custom`.")
    permissions: list[str]
    two_factor_required: bool = Field(
        default=False,
        description="The organization requires two-factor authentication and the caller hasn't turned it on: every "
        "other organization route answers 403 `two_factor_required` until they do.",
    )
    plan: EntitlementsOut | None = Field(
        default=None, description="The plan's features and limits when billing is on; null: nothing is limited."
    )
    read_only: bool = Field(default=False, description="A platform operator viewing the organization (read-only).")


def _org_out(org_id: uuid.UUID, slug: str, name: str, role: str) -> OrgOut:
    return OrgOut(id=encode_public_id("org", org_id), slug=slug, name=name, role=Role(role))


async def _current_org_out(org: OrgContext, settings: Settings, *, slug: str, name: str) -> CurrentOrgOut:
    plan = None
    if settings.billing_enabled:
        async with org.session() as session:
            plan = entitlements_out(await entitlements(session, settings, org.org_id))
    return CurrentOrgOut(
        id=encode_public_id("org", org.org_id),
        slug=slug,
        name=name,
        role=org.role,
        custom_role=role_ref(org.custom_role_id, org.custom_role_name),
        permissions=sorted(p.value for p in org.granted),
        two_factor_required=org.two_factor_missing,
        plan=plan,
        read_only=org.read_only,
    )


@router.get("/orgs", operation_id="listMyOrgs")
async def list_my_orgs(auth: CurrentUser, db: Db) -> list[OrgOut]:
    """Organizations the signed-in user belongs to (org switcher)."""
    async with scoped_session(db, user_id=auth.user.id) as session:
        rows = (
            await session.execute(
                select(Organization.id, Organization.slug, Organization.name, Membership.role)
                .join(Membership, Membership.organization_id == Organization.id)
                .where(Membership.user_id == auth.user.id)
                .order_by(Organization.name)
            )
        ).all()
    return [_org_out(row.id, row.slug, row.name, row.role) for row in rows]


class CreateOrgIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=63)


@router.post("/orgs", status_code=201, operation_id="createOrg")
async def create_org(body: CreateOrgIn, request: Request, auth: CurrentUser, db: Db, settings: AppSettings) -> OrgOut:
    if settings.billing_enabled:
        await ensure_no_other_free_org(db, auth.user.id)
    organization = await create_organization(
        db, owner_id=auth.user.id, name=body.name, slug=body.slug, ip=client_ip(request)
    )
    if settings.billing_enabled:  # the Free plan's first monthly pages (D-018)
        async with tenant_session(db, organization.id) as session:
            await ledger.ensure_period_grant(session, organization.id, clock.utcnow())
    return _org_out(organization.id, organization.slug, organization.name, Role.OWNER)


@router.get("/org", operation_id="getCurrentOrg")
async def get_current_org(org: OrgReaderNo2FA, settings: AppSettings) -> CurrentOrgOut:
    """The organization named by `X-DocExtract-Org`, with the caller's role and permissions (and its plan)."""
    return await _current_org_out(org, settings, slug=org.slug, name=org.name)


class UpdateOrgIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=63)


@router.patch("/org", operation_id="updateCurrentOrg")
async def update_current_org(
    body: UpdateOrgIn, request: Request, org: OrgAdmin, settings: AppSettings
) -> CurrentOrgOut:
    new_slug = validate_slug(body.slug) if body.slug is not None else None
    changes: dict[str, str] = {}
    try:
        async with org.session() as session:
            organization = await session.get(Organization, org.org_id)
            assert organization is not None
            if body.name is not None and body.name.strip() != organization.name:
                organization.name = changes["name"] = body.name.strip()
            if new_slug is not None and new_slug != organization.slug:
                organization.slug = changes["slug"] = new_slug
            if changes:
                await session.flush()
                await record(
                    session,
                    "org.updated",
                    organization_id=org.org_id,
                    actor_user_id=org.user_id,
                    meta=changes,
                    ip=client_ip(request),
                )
            slug, name = organization.slug, organization.name
    except IntegrityError:
        raise APIError(409, "slug_taken", "That URL is already taken. Choose another.", field="slug") from None
    return await _current_org_out(org, settings, slug=slug, name=name)


# --- members -----------------------------------------------------------------------------------


class MemberUser(BaseModel):
    id: str
    email: str
    name: str


class MemberOut(BaseModel):
    id: str
    user: MemberUser
    role: Role
    custom_role: CustomRoleRef | None = None
    joined_at: datetime


def _member_user(user: User) -> MemberUser:
    return MemberUser(id=user_public_id(user.id), email=user.email, name=user.name)


@router.get("/org/members", operation_id="listMembers")
async def list_members(org: OrgReader) -> list[MemberOut]:
    async with org.session() as session:
        rows = (
            await session.execute(
                select(Membership, User)
                .join(User, User.id == Membership.user_id)
                .where(Membership.organization_id == org.org_id)
                .order_by(Membership.created_at)
            )
        ).all()
        names = await role_names(session, {m.custom_role_id for m, _ in rows if m.custom_role_id})
    return [
        MemberOut(
            id=encode_public_id("mem", membership.id),
            user=_member_user(user),
            role=Role(membership.role),
            custom_role=role_ref(membership.custom_role_id, names.get(membership.custom_role_id))
            if membership.custom_role_id
            else None,
            joined_at=membership.created_at,
        )
        for membership, user in rows
    ]


class UpdateMemberIn(BaseModel):
    role: Role
    custom_role_id: str | None = Field(default=None, description="The custom role (`rol_…`) when `role` is `custom`.")


async def _locked_membership(session: AsyncSession, org: OrgContext, member_id: str) -> Membership:
    membership = await session.get(Membership, _decode("mem", member_id, "Member"), with_for_update=True)
    if membership is None or membership.organization_id != org.org_id:
        raise APIError(404, "not_found", "Member not found.")
    return membership


def _name(names: dict[uuid.UUID, str], role_id: uuid.UUID | None) -> str | None:
    return names.get(role_id) if role_id is not None else None


def _role_label(role: str, custom_role_id: uuid.UUID | None) -> str:
    return f"custom:{encode_public_id('rol', custom_role_id)}" if custom_role_id else role


@router.patch("/org/members/{member_id}", operation_id="updateMember")
async def update_member(member_id: str, body: UpdateMemberIn, request: Request, org: MemberManager) -> Done:
    async with org.session() as session:
        membership = await _locked_membership(session, org, member_id)
        current = await held_permissions(session, membership.role, membership.custom_role_id)
        if not can_grant(org.role, org.granted, membership.role, current):
            raise APIError(
                403,
                "forbidden",
                "Only owners can change an owner, and nobody changes a member with permissions they don't hold.",
            )
        ent = await entitlements(session, request.app.state.settings, org.org_id)
        custom_role_id, _ = await resolve_grant(session, org, ent, body.role, body.custom_role_id)
        if membership.role == body.role and membership.custom_role_id == custom_role_id:
            return Done()
        if body.role != Role.OWNER:
            await ensure_not_last_owner(session, org.org_id, membership)
        previous = _role_label(membership.role, membership.custom_role_id)
        membership.role, membership.custom_role_id = body.role, custom_role_id
        await record(
            session,
            "member.role_changed",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=member_id,
            meta={"from": previous, "to": _role_label(body.role, custom_role_id)},
            ip=client_ip(request),
        )
    return Done()


@router.delete("/org/members/{member_id}", operation_id="removeMember")
async def remove_member(member_id: str, request: Request, org: MemberManager) -> Done:
    async with org.session() as session:
        membership = await _locked_membership(session, org, member_id)
        current = await held_permissions(session, membership.role, membership.custom_role_id)
        if not can_grant(org.role, org.granted, membership.role, current):
            raise APIError(
                403,
                "forbidden",
                "Only owners can remove an owner, and nobody removes a member with permissions they don't hold.",
            )
        await ensure_not_last_owner(session, org.org_id, membership)
        await session.delete(membership)
        await record(
            session,
            "member.removed",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=member_id,
            ip=client_ip(request),
        )
    return Done()


@router.post("/org/leave", operation_id="leaveOrg")
async def leave_org(request: Request, org: OrgReaderNo2FA) -> Done:
    async with org.session() as session:
        membership = (
            await session.execute(
                select(Membership)
                .where(Membership.organization_id == org.org_id, Membership.user_id == org.user_id)
                .with_for_update()
            )
        ).scalar_one()
        await ensure_not_last_owner(session, org.org_id, membership)
        await session.delete(membership)
        await record(
            session, "member.left", organization_id=org.org_id, actor_user_id=org.user_id, ip=client_ip(request)
        )
    return Done()


# --- invitations -------------------------------------------------------------------------------


class InvitationOut(BaseModel):
    id: str
    email: str
    role: Role
    custom_role: CustomRoleRef | None = None
    invited_by: MemberUser | None
    created_at: datetime
    expires_at: datetime
    expired: bool


class CreateInvitationIn(BaseModel):
    email: str = Field(max_length=320)
    role: Role
    custom_role_id: str | None = Field(default=None, description="The custom role (`rol_…`) when `role` is `custom`.")


def _invitation_out(invitation: Invitation, inviter: User | None, role_name: str | None = None) -> InvitationOut:
    return InvitationOut(
        id=encode_public_id("inv", invitation.id),
        email=invitation.email,
        role=Role(invitation.role),
        custom_role=role_ref(invitation.custom_role_id, role_name),
        invited_by=_member_user(inviter) if inviter else None,
        created_at=invitation.created_at,
        expires_at=invitation.expires_at,
        expired=invitation.expires_at <= clock.utcnow(),
    )


@router.get("/org/invitations", operation_id="listInvitations")
async def list_invitations(org: MemberManager) -> list[InvitationOut]:
    async with org.session() as session:
        rows = (
            await session.execute(
                select(Invitation, User)
                .outerjoin(User, User.id == Invitation.invited_by)
                .where(Invitation.organization_id == org.org_id, Invitation.accepted_at.is_(None))
                .order_by(Invitation.created_at.desc())
            )
        ).all()
        names = await role_names(session, {i.custom_role_id for i, _ in rows if i.custom_role_id})
    return [
        _invitation_out(
            invitation, inviter, names.get(invitation.custom_role_id) if invitation.custom_role_id else None
        )
        for invitation, inviter in rows
    ]


@router.post("/org/invitations", status_code=201, operation_id="createInvitation")
async def create_invitation(body: CreateInvitationIn, request: Request, org: MemberManager) -> InvitationOut:
    email = normalize_email(body.email)
    now = clock.utcnow()
    async with org.session() as session:
        ent = await entitlements(session, request.app.state.settings, org.org_id)
        custom_role_id, _ = await resolve_grant(session, org, ent, body.role, body.custom_role_id)
        already_member = (
            await session.execute(
                select(Membership.id)
                .join(User, User.id == Membership.user_id)
                .where(Membership.organization_id == org.org_id, User.email == email)
            )
        ).first()
        if already_member:
            raise APIError(409, "already_member", "That person is already a member.")
        pending = (
            await session.execute(
                select(Invitation).where(
                    Invitation.organization_id == org.org_id,
                    Invitation.email == email,
                    Invitation.accepted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if pending is not None and pending.expires_at > now:
            raise APIError(409, "invitation_exists", "That person already has a pending invitation. Resend it instead.")
        if ent.limit("members") is not None:
            ent.check_limit(
                "members", await seats_used(session, org.org_id, now), what="members (pending invitations count)"
            )
        if pending is not None:  # expired: replace it
            await session.delete(pending)
            await session.flush()
        invitation = Invitation(
            id=uuid7(),
            organization_id=org.org_id,
            email=email,
            role=body.role,
            custom_role_id=custom_role_id,
            invited_by=org.user_id,
            expires_at=now + INVITATION_TTL,
            created_at=now,
        )
        session.add(invitation)
        await session.flush()
        await _queue(request).defer_in_tx(
            session, job_for(send_invitation_email, org_id=str(org.org_id), invitation_id=str(invitation.id))
        )
        await record(
            session,
            "invitation.created",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=email,
            meta={"role": _role_label(body.role, custom_role_id)},
            ip=client_ip(request),
        )
        inviter = await session.get(User, org.user_id)
        names = await role_names(session, {custom_role_id} if custom_role_id else set())
        return _invitation_out(invitation, inviter, names.get(custom_role_id) if custom_role_id else None)


async def _pending_invitation(session: AsyncSession, org: OrgContext, invitation_id: str) -> Invitation:
    invitation = await session.get(Invitation, _decode("inv", invitation_id, "Invitation"))
    if invitation is None or invitation.organization_id != org.org_id or invitation.accepted_at is not None:
        raise APIError(404, "not_found", "Invitation not found.")
    return invitation


@router.post("/org/invitations/{invitation_id}/resend", operation_id="resendInvitation")
async def resend_invitation(invitation_id: str, request: Request, org: MemberManager) -> InvitationOut:
    """Extend the invitation by 7 days and email a new link (the old link stops working)."""
    async with org.session() as session:
        invitation = await _pending_invitation(session, org, invitation_id)
        held = await held_permissions(session, invitation.role, invitation.custom_role_id)
        if not can_grant(org.role, org.granted, invitation.role, held):
            raise APIError(403, "forbidden", "Only owners can invite owners.")
        invitation.expires_at = clock.utcnow() + INVITATION_TTL
        await _queue(request).defer_in_tx(
            session, job_for(send_invitation_email, org_id=str(org.org_id), invitation_id=str(invitation.id))
        )
        await record(
            session,
            "invitation.resent",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=invitation.email,
            ip=client_ip(request),
        )
        inviter = await session.get(User, invitation.invited_by) if invitation.invited_by else None
        names = await role_names(session, {invitation.custom_role_id} if invitation.custom_role_id else set())
        return _invitation_out(
            invitation, inviter, names.get(invitation.custom_role_id) if invitation.custom_role_id else None
        )


@router.delete("/org/invitations/{invitation_id}", operation_id="revokeInvitation")
async def revoke_invitation(invitation_id: str, request: Request, org: MemberManager) -> Done:
    async with org.session() as session:
        invitation = await _pending_invitation(session, org, invitation_id)
        await session.delete(invitation)
        await record(
            session,
            "invitation.revoked",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=invitation.email,
            ip=client_ip(request),
        )
    return Done()


# --- accepting an invitation -------------------------------------------------------------------

_INVALID_INVITATION = "This invitation link is invalid or has expired. Ask for a new one."


async def _invitation_for_token(db: Database, token: str) -> tuple[Invitation, Organization, User | None]:
    async with db.sessionmaker() as session:
        row = (
            await session.execute(
                text("SELECT invitation_id, organization_id FROM auth_invitation_lookup(:h)"),
                {"h": token_hash(token)},
            )
        ).one_or_none()
    if row is None:
        raise APIError(400, "invalid_token", _INVALID_INVITATION)
    async with tenant_session(db, row.organization_id) as session:
        invitation = await session.get(Invitation, row.invitation_id)
        organization = await session.get(Organization, row.organization_id)
        inviter = await session.get(User, invitation.invited_by) if invitation and invitation.invited_by else None
    if invitation is None or organization is None or invitation.expires_at <= clock.utcnow():
        raise APIError(400, "invalid_token", _INVALID_INVITATION)
    if invitation.accepted_at is not None:
        raise APIError(400, "invalid_token", "This invitation has already been accepted.")
    return invitation, organization, inviter


class InvitationPreview(BaseModel):
    organization_name: str
    email: str
    role: Role
    invited_by: str | None
    expires_at: datetime
    account_exists: bool


@router.post("/invitations/inspect", operation_id="inspectInvitation", dependencies=[Depends(ip_rate_limit("auth"))])
async def inspect_invitation(body: TokenIn, db: Db) -> InvitationPreview:
    """What an invitation link is for, shown before accepting. Only the link holder can ask."""
    invitation, organization, inviter = await _invitation_for_token(db, body.token)
    async with db.sessionmaker() as session:
        exists = await find_user_id_by_email(session, invitation.email) is not None
    return InvitationPreview(
        organization_name=organization.name,
        email=invitation.email,
        role=Role(invitation.role),
        invited_by=(inviter.name or inviter.email) if inviter else None,
        expires_at=invitation.expires_at,
        account_exists=exists,
    )


class AcceptedInvitation(BaseModel):
    organization: OrgOut
    user: UserOut | None = None


async def _join(
    session: AsyncSession, invitation: Invitation, user_id: uuid.UUID, ip: str | None, ent: Entitlements
) -> None:
    """Add the membership (unless it exists) and mark the invitation accepted, exactly once."""
    fresh = await session.get(Invitation, invitation.id, with_for_update=True)
    if fresh is None or fresh.accepted_at is not None:
        raise APIError(400, "invalid_token", "This invitation has already been accepted.")
    if ent.limit("members") is not None:  # the plan may have shrunk since the invitation was sent
        members = (
            await session.execute(
                select(func.count())
                .select_from(Membership)
                .where(Membership.organization_id == invitation.organization_id)
            )
        ).scalar_one()
        ent.check_limit("members", members, what="members")
    already = (
        await session.execute(
            select(Membership.id).where(
                Membership.organization_id == invitation.organization_id, Membership.user_id == user_id
            )
        )
    ).first()
    if not already:
        session.add(
            Membership(
                organization_id=invitation.organization_id,
                user_id=user_id,
                role=invitation.role,
                custom_role_id=invitation.custom_role_id,
            )
        )
    fresh.accepted_at = clock.utcnow()
    await record(
        session,
        "invitation.accepted",
        organization_id=invitation.organization_id,
        actor_user_id=user_id,
        subject=invitation.email,
        meta={"role": invitation.role},
        ip=ip,
    )


@router.post("/invitations/accept", operation_id="acceptInvitation")
async def accept_invitation(body: TokenIn, request: Request, auth: CurrentUser, db: Db) -> AcceptedInvitation:
    """Join as the signed-in user; the account's email must be the invited address (D-024)."""
    invitation, organization, _ = await _invitation_for_token(db, body.token)
    if invitation.email != auth.user.email:
        raise APIError(
            403,
            "email_mismatch",
            f"This invitation is for {invitation.email}. Sign in with that account to accept it.",
        )
    async with scoped_session(db, org_id=invitation.organization_id, user_id=auth.user.id) as session:
        ent = await entitlements(session, request.app.state.settings, invitation.organization_id)
        await _join(session, invitation, auth.user.id, client_ip(request), ent)
    return AcceptedInvitation(
        organization=_org_out(organization.id, organization.slug, organization.name, invitation.role)
    )


class AcceptAsNewUserIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    password: str = Field(max_length=1024)


_ACCOUNT_EXISTS = "An account with this email exists. Sign in to accept the invitation."


@router.post(
    "/invitations/accept-new",
    operation_id="acceptInvitationAsNewUser",
    dependencies=[Depends(ip_rate_limit("auth"))],
)
async def accept_invitation_as_new_user(
    body: AcceptAsNewUserIn, request: Request, response: Response, db: Db, settings: AppSettings
) -> AcceptedInvitation:
    """Create an account from an invitation and sign in. The link proves the email address."""
    check_password_policy(body.password)
    invitation, organization, _ = await _invitation_for_token(db, body.token)
    async with db.sessionmaker() as session:
        if await find_user_id_by_email(session, invitation.email) is not None:
            raise APIError(409, "account_exists", _ACCOUNT_EXISTS)
    user_id = uuid7()
    try:
        async with scoped_session(db, org_id=invitation.organization_id, user_id=user_id) as session:
            ent = await entitlements(session, settings, invitation.organization_id)
            user = new_user(
                user_id,
                email=invitation.email,
                name=body.name,
                password_hash=hash_password(body.password),
                verified_at=clock.utcnow(),
            )
            session.add(user)
            await session.flush()
            await record(
                session, "user.registered", organization_id=None, actor_user_id=user_id, meta={"via": "invitation"}
            )
            await _join(session, invitation, user_id, client_ip(request), ent)
            auth_user = await start_session(session, response, settings, request, user, method="invitation")
    except IntegrityError:
        raise APIError(409, "account_exists", _ACCOUNT_EXISTS) from None
    return AcceptedInvitation(
        organization=_org_out(organization.id, organization.slug, organization.name, invitation.role),
        user=UserOut.of(auth_user),
    )
