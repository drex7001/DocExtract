# Roles and permissions

Every member of an organization has exactly one role. Roles are fixed (custom roles are an
enterprise feature). The source of truth is `backend/src/docextract/auth/permissions.py`; this page
mirrors it (decision D-024).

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
