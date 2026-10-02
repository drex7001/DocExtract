"""Roles and permissions (ARCHITECTURE.md §6.1; matrix approved in D-024, mirrored in
docs-site/roles.md). Later milestones check the permissions that already exist here.

Custom roles (M10, `ee/` feature `custom_roles`): a member with role `custom` holds the permissions of the
organization's custom role (`custom_roles.permissions`), never the owner-only ones. Granting a role needs
`members:manage` and every permission the role carries (nobody hands out more than they hold); only owners grant
the owner role.
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    DEVELOPER = "developer"
    REVIEWER = "reviewer"
    CUSTOM = "custom"  # the permissions of an organization-defined role (M10)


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

OWNER_ONLY = frozenset({Permission.ORG_DELETE, Permission.BILLING_MANAGE})
# What a custom role may hold.
ASSIGNABLE_PERMISSIONS = frozenset(Permission) - OWNER_ONLY

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.OWNER: _ADMINS | OWNER_ONLY,
    Role.ADMIN: _ADMINS,
    Role.DEVELOPER: _BUILDERS,
    Role.REVIEWER: _EVERYONE,
    Role.CUSTOM: frozenset(),  # resolved from the custom role
}
BUILTIN_ROLES = (Role.OWNER, Role.ADMIN, Role.DEVELOPER, Role.REVIEWER)


def role_permissions(role: Role | str, custom: frozenset[Permission] | None = None) -> frozenset[Permission]:
    """A role's permissions; for `custom`, the custom role's (owner-only permissions are never granted)."""
    if Role(role) is Role.CUSTOM:
        return (custom or frozenset()) & ASSIGNABLE_PERMISSIONS
    return ROLE_PERMISSIONS[Role(role)]


def parse_permissions(values: list[str] | tuple[str, ...]) -> frozenset[Permission]:
    """Stored custom-role permissions; names this build doesn't know (a newer version wrote them) are ignored."""
    known = {p.value for p in Permission}
    return frozenset(Permission(value) for value in values if value in known)


def has_permission(role: Role | str, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[Role(role)]


def permissions_for(role: Role | str, custom: frozenset[Permission] | None = None) -> list[str]:
    return sorted(p.value for p in role_permissions(role, custom))


def can_grant(
    actor_role: Role | str,
    actor_permissions: frozenset[Permission],
    target_role: Role | str,
    target_permissions: frozenset[Permission],
) -> bool:
    """Whether the actor may give a member (or an invitation) this role, or change / remove a member holding it:
    owners may do anything; otherwise `members:manage`, never the owner role, and no permission the actor lacks."""
    if Role(actor_role) is Role.OWNER:
        return True
    return (
        Permission.MEMBERS_MANAGE in actor_permissions
        and Role(target_role) is not Role.OWNER
        and target_permissions <= actor_permissions
    )


def can_assign_role(actor: Role | str, target_role: Role | str) -> bool:
    """Built-in roles only: only owners grant (or take away) the owner role; admins manage everyone else (D-024)."""
    return can_grant(actor, ROLE_PERMISSIONS[Role(actor)], target_role, ROLE_PERMISSIONS[Role(target_role)])
