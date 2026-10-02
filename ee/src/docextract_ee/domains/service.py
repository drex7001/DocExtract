"""Verified email domains (D-041). SAML just-in-time accounts, SAML sign-in to an existing account and SCIM
provisioning act only on email addresses whose domain the organization verified — otherwise one organization's identity
provider could sign in as, or create, someone at another company.

An owner or admin claims a domain and publishes `docextract-verification=<token>` as a TXT record on it; verification
looks the record up (dnspython, 5 s). A platform admin may verify a domain by hand (internal domains without public
DNS, self-hosted). A verified domain belongs to one organization (a unique index); an unverified claim belongs to
nobody, so several organizations may claim the same domain until one proves it.
"""

from __future__ import annotations

import secrets
import uuid

import dns.asyncresolver
import dns.exception
import dns.resolver
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.errors import APIError
from docextract_ee.models import OrgDomain

TXT_PREFIX = "docextract-verification="
DNS_TIMEOUT_S = 5.0
MAX_DOMAINS = 50
_LABEL_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def normalize_domain(value: str) -> str:
    """Lower-case ASCII (IDNA) form; refuses anything that isn't a plain registrable-looking host name."""
    domain = value.strip().lower().rstrip(".")
    if "@" in domain:
        domain = domain.rsplit("@", 1)[1]
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        raise APIError(400, "invalid_domain", "That is not a valid domain name.", field="domain") from None
    labels = domain.split(".")
    if (
        len(domain) > 253
        or len(labels) < 2
        or any(not label or len(label) > 63 or not set(label) <= _LABEL_CHARS for label in labels)
        or any(label.startswith("-") or label.endswith("-") for label in labels)
        or labels[-1].isdigit()
    ):
        raise APIError(400, "invalid_domain", "Enter a domain such as example.com.", field="domain")
    return domain


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower()


def new_token() -> str:
    return secrets.token_hex(16)


async def txt_records(domain: str) -> list[str]:
    """The domain's TXT strings ([] when it has none or doesn't resolve)."""
    resolver = dns.asyncresolver.Resolver()
    resolver.lifetime = DNS_TIMEOUT_S
    try:
        answer = await resolver.resolve(domain, "TXT")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers, dns.exception.Timeout):
        return []
    found = []
    for record in answer:
        found.append(b"".join(record.strings).decode("utf-8", "replace"))
    return found


async def owner_of(session: AsyncSession, domain: str) -> uuid.UUID | None:
    """The organization that verified `domain` (pre-authentication lookup, ids only)."""
    found: object = (await session.execute(text("SELECT ee_domain_owner(:d)"), {"d": domain})).scalar_one_or_none()
    return found if isinstance(found, uuid.UUID) else (uuid.UUID(str(found)) if found else None)


async def verified_domains(session: AsyncSession, org_id: uuid.UUID) -> set[str]:
    rows = await session.execute(
        select(OrgDomain.domain).where(OrgDomain.organization_id == org_id, OrgDomain.verified_at.is_not(None))
    )
    return set(rows.scalars())


async def is_verified_for(session: AsyncSession, org_id: uuid.UUID, email: str) -> bool:
    return email_domain(email) in await verified_domains(session, org_id)
