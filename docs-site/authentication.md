# Accounts, sign-in and security

How people get into DocExtract, and what an operator configures for it. Roles are described in
[roles.md](roles.md).

## First admin

Anyone who can reach the instance can create an account (sign-up is open on every instance). The
first platform admin comes from the command line:

```sh
docker compose exec app docextract create-admin --email you@example.com --org-name "Your company"
```

The password is prompted for (or read from stdin with `--password-stdin`); it needs at least
10 characters. On a laptop, `docextract create-admin --demo` seeds a demo organization with the
login `owner@example.com` / `password` and prints a live API key once. It refuses to run in cloud
mode, and on any `DOCEXTRACT_PUBLIC_BASE_URL` other than localhost unless you add `--insecure-demo`.

## Email

Sign-up confirmation, password reset and invitations are emailed. Links expire (confirmation 48 h,
reset 1 h, invitation 7 days) and carry their token after `#`, so it never reaches server logs.

| Variable | Meaning |
|---|---|
| `DOCEXTRACT_EMAIL_BACKEND` | `smtp`, `ses` (Amazon SES through its SMTP endpoint) or `console` (messages only go to the log) |
| `DOCEXTRACT_EMAIL_FROM` | Sender, e.g. `DocExtract <no-reply@docextract.example.com>` (default: `no-reply@` + the public host) |
| `DOCEXTRACT_SMTP_HOST`, `DOCEXTRACT_SMTP_PORT` | Server (port defaults to 587) |
| `DOCEXTRACT_SMTP_USERNAME`, `DOCEXTRACT_SMTP_PASSWORD` | Credentials, if the server needs them |
| `DOCEXTRACT_SMTP_SECURITY` | `starttls` (default), `tls` (implicit TLS, usually port 465) or `none` |

`docextract doctor` connects to the SMTP server and reports problems. With `console`, doctor warns:
people can't confirm their address unless an operator copies the link from the log.

## Single sign-on (OIDC)

Google, Microsoft and one generic OpenID Connect provider (Okta, Keycloak, Authentik, …) can be
enabled for the whole instance. Register this redirect URI with the provider:

```
<DOCEXTRACT_PUBLIC_BASE_URL>/api/internal/auth/oidc/<google|microsoft|generic>/callback
```

| Provider | Variables |
|---|---|
| Google | `DOCEXTRACT_OIDC_GOOGLE_CLIENT_ID`, `DOCEXTRACT_OIDC_GOOGLE_CLIENT_SECRET` |
| Microsoft | `DOCEXTRACT_OIDC_MICROSOFT_CLIENT_ID`, `DOCEXTRACT_OIDC_MICROSOFT_CLIENT_SECRET`, `DOCEXTRACT_OIDC_MICROSOFT_TENANT` (`common` by default, or `organizations`, `consumers`, a tenant id) |
| Generic | `DOCEXTRACT_OIDC_GENERIC_ISSUER` (e.g. `https://sso.example.com/realms/main`), `DOCEXTRACT_OIDC_GENERIC_CLIENT_ID`, `DOCEXTRACT_OIDC_GENERIC_CLIENT_SECRET`, `DOCEXTRACT_OIDC_GENERIC_NAME` (button label) |

How accounts are matched:

- A returning user is recognised by the provider's user id, even if their email changed there.
- A first sign-in joins an existing DocExtract account with the same email only when the provider
  says the email is verified (`email_verified`; for Microsoft, the optional `xms_edov` claim —
  Microsoft's plain `email` claim can be edited by tenant admins, so it is not trusted on its own).
- Otherwise a new account is created; if the email isn't verified by the provider, DocExtract sends
  its own confirmation email first.
- People who enabled two-factor authentication still enter their code after single sign-on.

SAML and SCIM are enterprise features.

## Two-factor authentication

Every user can turn on TOTP codes (any authenticator app) under **Account → Two-factor
authentication**. Enabling it shows 10 one-time recovery codes. Codes can't be reused, and five wrong
codes in five minutes pause the second step. The TOTP secret is stored encrypted.

An organization can **require** it (Settings → Security, `security:manage`): members without 2FA are refused
everywhere in that organization (`403 two_factor_required`) except seeing its name and leaving, and the dashboard
asks them to set it up. Whoever turns the requirement on must have 2FA already. SAML single sign-on per organization
is an Enterprise feature: [sso.md](sso.md).

## Sessions

Sessions last until 12 hours of inactivity, and at most 30 days. Changing or resetting a password
signs out every other session; users can also sign out individual browsers under **Account →
Sessions**. Ten wrong passwords for an address within 15 minutes pause sign-in for that address,
and unauthenticated pages allow 20 requests per minute per IP address.

## Encryption key rotation

Stored secrets (TOTP secrets now; webhook secrets and your own LLM/storage credentials later) are
encrypted with a per-value key wrapped by `DOCEXTRACT_ENCRYPTION_MASTER_KEY`. To rotate it:

1. Put the current key in `DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS` (comma-separated if several).
2. Set a new `DOCEXTRACT_ENCRYPTION_MASTER_KEY` (`openssl rand -hex 32`) and restart.
3. Run `docextract rotate-keys` (use `--dry-run` first to see the counts).
4. When `docextract doctor` reports every secret under the current key, remove the old key.

Losing the master key makes stored secrets unreadable: keep it in your secret manager.
