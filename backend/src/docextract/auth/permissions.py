"""Roles and permissions (ARCHITECTURE.md §6.1; matrix approved in D-024, mirrored in
docs-site/roles.md). Later milestones check the permissions that already exist here."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    DEVELOPER = "developer"
    REVIEWER = "reviewer"


class Permission(StrEnum):
    ORG_READ = "org:read"  # view the organization and its member list
    ORG_UPDATE = "org:update"  # rename, slug, processing and retention settings
    ORG_DELETE = "org:delete"  # delete the organization, transfer ownership
    MEMBERS_MANAGE = "members:manage"  # invitations, role changes, removals (owner rules apply)
    API_KEYS_MANAGE = "api_keys:manage"
    WEBHOOKS_MANAGE = "webhooks:manage"  # M5
    TEMPLATES_READ = "templates:read"  # M7
    TEMPLATES_MANAGE = "templates:manage"  # M7
    DOCUMENTS_WORK = "documents:work"  # view, upload, re-run, correct, approve, export (M3/M6)
    DOCUMENTS_DELETE = "documents:delete"
    ANALYTICS_READ = "analytics:read"  # M9
    BILLING_READ = "billing:read"  # M8
    BILLING_MANAGE = "billing:manage"  # M8
    SECURITY_MANAGE = "security:manage"  # BYO storage / LLM keys, 2FA enforcement, SSO (M10)
    AUDIT_READ = "audit:read"


_EVERYONE = frozenset(
    {
        Permission.ORG_READ,
        Permission.TEMPLATES_READ,
        Permission.DOCUMENTS_WORK,
        Permission.ANALYTICS_READ,
    }
)
_BUILDERS = _EVERYONE | {
    Permission.API_KEYS_MANAGE,
    Permission.WEBHOOKS_MANAGE,
    Permission.TEMPLATES_MANAGE,
    Permission.DOCUMENTS_DELETE,
}
_ADMINS = _BUILDERS | {
    Permission.ORG_UPDATE,
    Permission.MEMBERS_MANAGE,
    Permission.BILLING_READ,
    Permission.SECURITY_MANAGE,
    Permission.AUDIT_READ,
}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: _ADMINS | {Permission.ORG_DELETE, Permission.BILLING_MANAGE},
    Role.ADMIN: _ADMINS,
    Role.DEVELOPER: _BUILDERS,
    Role.REVIEWER: _EVERYONE,
}


def has_permission(role: Role | str, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[Role(role)]


def permissions_for(role: Role | str) -> list[str]:
    return sorted(p.value for p in ROLE_PERMISSIONS[Role(role)])


def can_assign_role(actor: Role | str, target_role: Role | str) -> bool:
    """Only owners grant (or take away) the owner role; admins manage everyone else (D-024)."""
    return Role(actor) is Role.OWNER or (has_permission(actor, Permission.MEMBERS_MANAGE) and target_role != Role.OWNER)
