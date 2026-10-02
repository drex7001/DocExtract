# SAML single sign-on

Members of an organization can sign in through the company's identity provider (Okta, Microsoft Entra ID, Google
Workspace, OneLogin, JumpCloud, Keycloak… anything that speaks SAML 2.0). It is an Enterprise feature: the Enterprise
plan in the cloud, a licence on a self-hosted instance ([licensing.md](licensing.md)). Instance-wide OIDC sign-in
(Google, Microsoft, any OIDC provider — community edition) is a different thing: [authentication.md](authentication.md).

Settings → Security, as an owner or admin (`security:manage`).

## 1. Verify your email domains

Single sign-on and SCIM only act on people whose email address is on a domain your organization has proven it controls
— otherwise one organization's identity provider could sign in as someone at another company. Add the domain, publish
the TXT record shown on the domain itself, then **Verify**:

```
example.com.  TXT  "docextract-verification=4f3c…"
```

DNS changes can take a while; verify again later if it isn't found yet. A verified domain belongs to one organization.
On a self-hosted instance, a platform admin can verify an internal domain without DNS (operator console →
organization → Verified domains).

## 2. Create the application in your identity provider

The Security page shows what to give your identity provider:

| DocExtract shows | Your identity provider calls it |
|---|---|
| Entity ID | Audience URI, SP Entity ID, Identifier |
| ACS URL | Single sign-on URL, Reply URL, Assertion Consumer Service URL |
| Metadata URL | Service provider metadata (some providers import it) |

- **Name ID**: the user's email address (format `emailAddress`), or any stable id plus an `email` attribute.
- **Attributes** (optional): `email`, and `displayName` / `name` for the person's name. Other names: set them in
  DocExtract's "Email attribute" / "Name attribute".
- **Signing**: sign the assertion or the response, with SHA-256 (SHA-1 is refused). Don't encrypt the assertion.

Okta: *Applications → Create App Integration → SAML 2.0*, Single sign-on URL = ACS URL, Audience URI = Entity ID,
Name ID format = EmailAddress, Application username = Email. Entra ID: *Enterprise applications → New application →
Create your own → SAML*, Identifier = Entity ID, Reply URL = ACS URL. Google Workspace: *Apps → Web and mobile apps →
Add custom SAML app*, ACS URL and Entity ID, Name ID = Primary email.

## 3. Paste the identity provider's metadata

Download its metadata XML (Okta: *Sign On → Metadata URL*; Entra: *Federation Metadata XML*) and paste it into
"Identity provider metadata". DocExtract reads the entity id, the sign-in URL (HTTP-Redirect binding) and the signing
certificate(s) — several during a certificate rollover. Choose the **role of new members**, tick **Turn on SAML
sign-in**, save.

## Signing in

On the sign-in page, people enter their work email and choose **Sign in with SSO**; DocExtract finds the
organization by the email's domain and sends them to the identity provider. Bookmarks can go straight to
`/saml/<organization id>/login` (the Security page's "login URL").

- Someone signing in for the first time gets an account (no password; they can set one with "Forgot password") and
  joins the organization with the default role.
- Someone who already has an account with that email is linked to it, keeps their role, and can use either way to
  sign in (unless SSO is required, below).
- Accounts with two-factor authentication still enter their code.

## Requiring SSO

**Require SAML** stops password and Google / Microsoft (OIDC) sign-in for everyone whose email is on the
organization's verified domains: they get "Your organization requires single sign-on" and a button to continue with
SSO. The organization's **owners keep their password** — the way back in if the identity provider is down or
misconfigured.

## What DocExtract checks

Every response is verified against the identity provider's certificate; only the signed part is read (XML signature
wrapping fails), and it must come from the configured issuer, for this service (audience), to the ACS URL
(recipient), in answer to a sign-in started in the same browser within ten minutes (`InResponseTo`), inside its
validity window (two minutes of clock skew), and only once. Responses the identity provider sends unasked
(IdP-initiated sign-in) are refused for that reason: start from DocExtract or the bookmark URL.

## Troubleshooting

The sign-in page explains failures; the API logs `saml_response_refused` with the reason.

| Shown | Meaning |
|---|---|
| `saml_state` | The sign-in took longer than ten minutes, cookies are blocked, or it was started at the identity provider. Start again from DocExtract. |
| `saml_bad_signature` | The signature doesn't verify: the certificate changed (paste the new metadata), or SHA-1 is in use. |
| `saml_invalid` | Audience, ACS URL, issuer or request mismatch: compare the identity provider's settings with the Security page. |
| `saml_expired` | Clocks are more than two minutes apart. |
| `sso_domain_not_verified` | The person's email domain isn't verified for the organization. |
| `saml_email_missing` | No email attribute and the Name ID isn't an email: set the attribute name. |
| `saml_unsupported` | The assertion is encrypted: turn encryption off. |
| `saml_replayed` | The same response was posted twice (the browser's back button): sign in again. |

Changes to the SSO settings are in the audit log (`sso.updated`).
