# Roles and permissions

Every member of an organization has exactly one role: a built-in one below, or one of the organization's custom
roles (Enterprise). The source of truth is `backend/src/docextract/auth/permissions.py`; this page mirrors it
(decision D-024).

| Area | Action | Owner | Admin | Developer | Reviewer |
|---|---|:-:|:-:|:-:|:-:|
| Organization | View the organization and its member list | ✓ | ✓ | ✓ | ✓ |
| | Rename, change the URL slug, processing and retention settings | ✓ | ✓ | – | – |
| | Delete the organization, transfer ownership | ✓ | – | – | – |
| Members | Invite, resend or revoke invitations, change roles, remove members | ✓ | ✓¹ | – | – |
| API keys | List, create, revoke | ✓ | ✓ | ✓ | – |
| Webhooks | View, manage, rotate the secret, resend deliveries | ✓ | ✓ | ✓ | – |
| Templates | View | ✓ | ✓ | ✓ | ✓ |
| | Create, edit, publish, set default, archive | ✓ | ✓ | ✓ | – |
| Documents | View, upload, re-run, correct, approve, export | ✓ | ✓ | ✓ | ✓ |
| | Delete | ✓ | ✓ | ✓ | – |
| Analytics | Overview, quality, usage | ✓ | ✓ | ✓ | ✓ |
| Billing (Cloud) | View plan, credits, invoices | ✓ | ✓ | – | – |
| | Change plan, top up, payment portal | ✓ | – | – | – |
| Security | BYO storage, BYO LLM keys, 2FA enforcement, SSO | ✓ | ✓ | – | – |
| Audit log | View | ✓ | ✓ | – | – |

¹ Admins cannot change or remove owners and cannot grant the owner role.

Rules:

- An organization can have several owners. Only owners grant or remove the owner role. The last
  owner cannot leave, be removed or be demoted — promote someone else first.
- Anyone can leave an organization (except its last owner).
- API keys belong to the organization, not to the member who created them: removing a member does
  not revoke their keys. Keys carry scopes (`extractions:write`, `extractions:read`,
  `templates:read`), not roles.
- Platform admins (Cloud operators) have no implicit access to organizations; the operator console
  offers read-only impersonation for an hour, recorded in the organization's own audit log
  ([operator.md](operator.md)).
- An organization may **require two-factor authentication** (Settings → Security): members without it can only
  see the organization's name and leave until they turn it on.

## Custom roles (Enterprise)

Settings → Roles shows the matrix above and the organization's own roles. Owners and admins with `members:manage`
create a role from any of the permissions (`org:read`, `org:update`, `members:manage`, `api_keys:manage`,
`webhooks:manage`, `templates:read`, `templates:manage`, `documents:work`, `documents:delete`, `analytics:read`,
`billing:read`, `security:manage`, `audit:read`) — never deleting the organization or managing billing, which stay
with owners — and assign it to members and invitations like a built-in role.

- **Nobody hands out more than they hold**: granting a role, editing or deleting a custom role, or changing or
  removing a member needs `members:manage` and every permission involved (owners can do anything). A custom role with
  `members:manage` alone can't create admins.
- Editing a role changes what its members may do at once. A role still used by a member, an invitation, the SSO
  default or a SCIM group can't be deleted.
- At most 50 per organization; names are unique, built-in names are reserved. Changes are audited (`role.*`,
  `member.role_changed`).
- If the Enterprise licence or plan lapses, members keep their custom roles and permissions; only creating, editing
  and assigning custom roles stops.
