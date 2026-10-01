"""Organization creation (with a unique URL slug) and membership rules (D-024)."""

from __future__ import annotations

import re
import secrets
import unicodedata
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.service import record
from docextract.auth.models import User
from docextract.auth.permissions import Role
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.errors import APIError
from docextract.ids import uuid7
from docextract.orgs.models import Invitation, Membership, Organization

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,46}[a-z0-9])$")
RESERVED_SLUGS = frozenset(
    {
        "admin",
        "api",
        "app",
        "assets",
        "auth",
        "billing",
        "docs",
        "files",
        "help",
        "invitations",
        "login",
        "logout",
        "me",
        "new",
        "onboarding",
        "register",
        "settings",
        "static",
        "support",
        "v1",
        "www",
    }
)


def slugify(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:40].strip("-")


def validate_slug(slug: str) -> str:
    slug = slug.strip().lower()
    if not SLUG_RE.match(slug) or "--" in slug:
        raise APIError(
            400,
            "invalid_slug",
            "Use 3 to 48 lowercase letters, digits and single hyphens, starting and ending with a letter or digit.",
            field="slug",
        )
    if slug in RESERVED_SLUGS:
        raise APIError(400, "invalid_slug", "That URL is reserved. Choose another.", field="slug")
    return slug


def slug_candidates(name: str) -> list[str]:
    """The slugified name if usable, then the same with random suffixes."""
    base = slugify(name)
    usable = len(base) >= 3 and base not in RESERVED_SLUGS and SLUG_RE.match(base) and "--" not in base
    stem = base or "org"
    return ([base] if usable else []) + [f"{stem}-{secrets.token_hex(2)}" for _ in range(5)]


async def create_organization(
    db: Database, *, owner_id: uuid.UUID, name: str, slug: str | None = None, ip: str | None = None
) -> Organization:
    """Create an organization with `owner_id` as its owner. An explicit slug that is taken → 409;
    a derived one gets a random suffix until it is free."""
    name = name.strip()
    if not name:
        raise APIError(400, "invalid_request", "Enter a name.", field="name")
    candidates = [validate_slug(slug)] if slug else slug_candidates(name)
    org_id = uuid7()
    async with scoped_session(db, org_id=org_id, user_id=owner_id) as session:
        for candidate in candidates:
            organization = Organization(id=org_id, name=name, slug=candidate, created_at=clock.utcnow())
            try:
                async with session.begin_nested():
                    session.add(organization)
                    await session.flush()
            except IntegrityError:
                continue
            session.add(Membership(organization_id=org_id, user_id=owner_id, role=Role.OWNER))
            await record(
                session, "org.created", organization_id=org_id, actor_user_id=owner_id, subject=candidate, ip=ip
            )
            return organization
    raise APIError(409, "slug_taken", "That URL is already taken. Choose another.", field="slug")


async def ensure_no_other_free_org(db: Database, user_id: uuid.UUID) -> None:
    """With billing, one Free organization per person (§14.2: the free tier's abuse guard): owning one already
    refuses another until it is upgraded."""
    from docextract.billing.models import Plan  # billing imports this package

    async with scoped_session(db, user_id=user_id) as session:
        free = (
            await session.execute(
                select(Organization.name)
                .join(Membership, Membership.organization_id == Organization.id)
                .outerjoin(Plan, Plan.id == Organization.plan_id)
                .where(
                    Membership.user_id == user_id,
                    Membership.role == Role.OWNER,
                    (Organization.plan_id.is_(None)) | (Plan.key == "free"),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
    if free is not None:
        raise APIError(
            403,
            "plan_limit_reached",
            f"You already own a Free organization ({free}). Upgrade it to create another one.",
            limit_name="free_organizations",
            limit=1,
            used=1,
            plan="free",
        )


async def seats_used(session: AsyncSession, org_id: uuid.UUID, now: datetime) -> int:
    """Members plus pending (unexpired) invitations: what the plans' `members` limit counts (§14.2)."""
    members = (
        await session.execute(select(func.count()).select_from(Membership).where(Membership.organization_id == org_id))
    ).scalar_one()
    pending = (
        await session.execute(
            select(func.count())
            .select_from(Invitation)
            .where(Invitation.organization_id == org_id, Invitation.accepted_at.is_(None), Invitation.expires_at > now)
        )
    ).scalar_one()
    return int(members) + int(pending)


async def ensure_not_last_owner(session: AsyncSession, org_id: uuid.UUID, membership: Membership) -> None:
    """Refuse to remove or demote the only owner. Owner rows are locked so concurrent demotions can't
    leave the organization without one."""
    if membership.role != Role.OWNER:
        return
    owners = list(
        (
            await session.execute(
                select(Membership.id)
                .where(Membership.organization_id == org_id, Membership.role == Role.OWNER)
                .with_for_update()
            )
        ).scalars()
    )
    if owners == [membership.id]:
        raise APIError(409, "last_owner", "An organization needs at least one owner. Make someone else an owner first.")


async def member_names(session: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Display names (name, else email) of users; RLS shows the current organization's members only."""
    if not user_ids:
        return {}
    rows = (await session.execute(select(User.id, User.name, User.email).where(User.id.in_(user_ids)))).all()
    return {row.id: row.name or row.email for row in rows}
