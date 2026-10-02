# SCIM provisioning

With SCIM 2.0 your identity provider adds people to the organization, updates them and removes them when they leave
— no invitations. An Enterprise feature (the Enterprise plan; a licence when self-hosted, [licensing.md](licensing.md)).
It works with or without [SAML sign-in](sso.md); it acts only on [verified domains](sso.md#1-verify-your-email-domains).

## Set up

1. Settings → Security → SCIM: copy the **SCIM base URL** (`https://<your instance>/scim/v2`) and create a token —
   it is shown once; give both to the identity provider (authentication: HTTP header / OAuth bearer token).
2. Okta: *Provisioning → Integration → SCIM connector base URL*, unique identifier field `userName`, actions *Push New
   Users, Push Profile Updates, Push Groups*, authentication *HTTP Header*. Entra ID: *Provisioning → Automatic*,
   Tenant URL = base URL, Secret token = the token.
3. Assign people and groups to the application.

Tokens can be revoked at any time (at most five live at once); their last use is shown.

## What happens

| The identity provider… | DocExtract |
|---|---|
| creates a user (`userName` = email on a verified domain) | links the account with that email or creates one (verified, no password), and makes it a member |
| deactivates the user (`active: false`) | removes the membership; the person's other organizations are untouched |
| reactivates it | the membership comes back with the role its groups give |
| deletes it | removes the membership and forgets the SCIM record |
| renames it | updates the name DocExtract shows for SCIM; the email (`userName`) can't change through SCIM |
| pushes groups and their members | keeps them; map a group to a role in Settings → Security → SCIM |

**Roles.** A member's role is the highest built-in role mapped to any of their groups (admin > developer > reviewer),
else a custom role mapped to one, else the default role of the SSO settings (reviewer until set). Changing a group's
mapping applies to its members at once. SCIM never makes anyone an owner and never changes an owner's role; the last
owner can't be deprovisioned (the identity provider gets `409`).

Users outside the verified domains are refused (`400 invalidValue`). Everything is in the audit log (`scim.*`).

## Supported

`/ServiceProviderConfig`, `/ResourceTypes`, `/Schemas`; `/Users` and `/Groups` — list with `startIndex` / `count`
(at most 200) and an `eq` filter on `userName`, `externalId`, `id` (users) or `displayName`, `externalId`, `id`
(groups); get, create, replace (`PUT`), patch (`add` / `replace` / `remove`, Okta's and Entra ID's shapes), delete.
Not supported: bulk, sorting, ETags, password changes. 600 requests per minute per organization; errors use SCIM's
error format.
