"""`docextract create-admin`: the first platform admin, and the `--demo` seed (ARCHITECTURE.md §20 M2;
guard from D-013). Built-in templates join the demo seed in M3/M4, demo plans in M8."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError

from docextract import clock
from docextract.audit.service import record
from docextract.auth.api_keys import generate_key
from docextract.auth.models import ApiKey
from docextract.auth.passwords import hash_password
from docextract.auth.service import find_user_id_by_email, new_user, normalize_email
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.ids import uuid7
from docextract.orgs.models import Organization
from docextract.orgs.service import create_organization

DEMO_EMAIL = "owner@example.com"
DEMO_PASSWORD = "password"  # noqa: S105 - the documented demo credential, localhost only
DEMO_ORG_NAME = "Demo"


class BootstrapError(RuntimeError):
    pass


@dataclass(frozen=True)
class CreatedAdmin:
    user_id: uuid.UUID
    email: str
    organization: Organization | None


@dataclass(frozen=True)
class DemoSeed:
    admin: CreatedAdmin
    api_key: str


def demo_refusal(settings: Settings, *, insecure_demo: bool) -> str | None:
    """Why `--demo` must not run here (D-013), or None."""
    if settings.deployment_mode == "cloud":
        return "--demo is refused in cloud mode: it creates a well-known password."
    if not settings.is_localhost and not insecure_demo:
        return (
            f"--demo creates the well-known login {DEMO_EMAIL} / {DEMO_PASSWORD}, and "
            f"DOCEXTRACT_PUBLIC_BASE_URL ({settings.public_origin}) is not localhost. "
            "Re-run with --insecure-demo if this instance is not reachable by anyone else."
        )
    return None


async def create_admin(db: Database, *, email: str, name: str, password: str, org_name: str | None) -> CreatedAdmin:
    """A verified platform admin (and, optionally, an organization they own)."""
    email = normalize_email(email)
    async with db.sessionmaker() as session:
        if await find_user_id_by_email(session, email) is not None:
            raise BootstrapError(f"a user with the email {email} already exists")
    user_id = uuid7()
    try:
        async with scoped_session(db, user_id=user_id) as session:
            session.add(
                new_user(
                    user_id,
                    email=email,
                    name=name,
                    password_hash=hash_password(password),
                    verified_at=clock.utcnow(),
                    is_platform_admin=True,
                )
            )
            await session.flush()
            await record(
                session, "user.registered", organization_id=None, actor_user_id=user_id, meta={"via": "create-admin"}
            )
    except IntegrityError as exc:
        raise BootstrapError(f"a user with the email {email} already exists") from exc
    organization = await create_organization(db, owner_id=user_id, name=org_name) if org_name else None
    return CreatedAdmin(user_id=user_id, email=email, organization=organization)


async def seed_demo(db: Database) -> DemoSeed:
    """Demo organization, owner `owner@example.com` / `password`, and a live API key (printed once)."""
    admin = await create_admin(db, email=DEMO_EMAIL, name="Demo Owner", password=DEMO_PASSWORD, org_name=DEMO_ORG_NAME)
    assert admin.organization is not None
    org_id = admin.organization.id
    new = generate_key("live")
    async with scoped_session(db, org_id=org_id, user_id=admin.user_id) as session:
        key_id = uuid7()
        session.add(
            ApiKey(
                id=key_id,
                organization_id=org_id,
                name="Demo key",
                mode="live",
                prefix=new.prefix,
                hash=new.hash,
                scopes=["extractions:write", "extractions:read", "templates:read"],
                created_by=admin.user_id,
                created_at=clock.utcnow(),
            )
        )
        await session.flush()
        await record(
            session,
            "api_key.created",
            organization_id=org_id,
            actor_user_id=admin.user_id,
            meta={"name": "Demo key", "mode": "live", "prefix": new.prefix, "via": "create-admin --demo"},
        )
    return DemoSeed(admin=admin, api_key=new.key)
