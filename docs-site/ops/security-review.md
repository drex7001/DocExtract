# Security review — ARCHITECTURE.md §17, walked item by item (M11)

Review of 2026-10-02 on branch `m11-hardening-cloud` (release candidate for the first public version). Each §17 item
is listed with what implements it, the evidence that proves it (tests run in CI unless noted), and what was found.
**Findings** were fixed in M11 with a test unless marked *accepted* (with the reason) or *open*.

Automated scans run in CI on every pull request: Trivy (secrets, IaC misconfigurations of the Dockerfile, the Helm
chart and the Terraform, image vulnerabilities — fixable HIGH/CRITICAL fail the build; accepted findings and reasons in
[`.trivyignore.yaml`](../../.trivyignore.yaml) and inline `#trivy:ignore` comments), `pip-audit --strict` on the
hash-pinned lock, `npm audit --omit=dev`, the licence list, actionlint + shellcheck on the workflows, tflint.

## Summary of findings

| # | Severity | Finding | Status |
|---|---|---|---|
| F1 | High | No database URL gave TLS to both drivers: asyncpg refused libpq's `sslmode`, psycopg (the worker's queue pool) refused `ssl` — a TLS-only server (RDS's default `rds.force_ssl`) broke one of them, and certificate verification wasn't possible | Fixed: libpq parameters for both drivers, `verify-full`, inline CA (`DOCEXTRACT_DATABASE_CA_CERT_PEM`); `test_db_tls.py` against a TLS-only PostgreSQL |
| F2 | High | The admin role needed `BYPASSRLS`, which RDS's master user can't grant (D-020) — the Cloud couldn't run on RDS without weakening RLS | Fixed (D-043): `admin_access` policies, admin role without BYPASSRLS everywhere; the whole suite and the backup drill run that way |
| F3 | Medium | An organization's own LLM `base_url` was SSRF-checked only when saved; the SDK resolved it again per call, so DNS rebinding could reach the metadata endpoint or the private network | Fixed: `llm/egress.py` resolves, checks every address and pins each connection; `test_llm_egress.py` |
| F4 | Medium | `httpx` / `httpx2` logged every outbound URL at INFO — customers' webhook URLs (often secret themselves) ended up in logs | Fixed: those loggers at WARNING; `test_app.py::test_signed_file_links_stay_out_of_the_access_log` |
| F5 | Low | Access logs and traces recorded `/files/byo/<token>` paths, working links for five minutes | Fixed: the prefix only |
| F6 | Low | uvicorn's `server: uvicorn` banner | Fixed: `server_header=False` |
| F7 | Low | The image's apt layer could come from a stale build cache (six fixable HIGH CVEs in `libexpat1` on a cached local build) | Fixed: base digest refreshed; CI builds without cache and fails on fixable HIGH/CRITICAL |
| F8 | Low | Free-tier abuse with disposable addresses (deferred from M8) | Fixed: vendored CC0 list refused at sign-up when billing is on |
| F9 | Info | CSP `img-src` for S3 is `https://*.amazonaws.com` (presigned page images) | Accepted: narrow it with `DOCEXTRACT_STORAGE_PUBLIC_ENDPOINT` set to the bucket's endpoint |
| F10 | Info | BYO storage endpoints: obstore resolves DNS itself, so the save-time and open-time SSRF checks leave a rebinding window (D-042) | Accepted (documented): requests carry the organization's own credentials to object paths it doesn't control the start of; no AWS credentials endpoint path is reachable |
| F11 | Info | Placeholder legal terms: `SECURITY.md` response targets and safe harbour, `LICENSE-EE`, `CLA.md`, `TRADEMARK.md` | Open: legal review before the first public release |

## The checklist

### TLS everywhere; HSTS; strict CSP for the SPA

- **Browser ↔ app**: TLS at the proxy — Caddy profile (automatic certificates), Helm ingress, CloudFront (TLS 1.2_2021
  minimum, HTTP/3) and the ALB (TLS 1.3 policy) in Terraform. `PUBLIC_BASE_URL` must be https except on localhost
  (startup refuses otherwise, D-013). *Evidence: `test_config.py::test_http_allowed_only_for_localhost`,
  `scripts/smoke-caddy.sh` (CI `caddy`), `deploy/terraform/aws/tests/stack.tftest.hcl`.*
- **HSTS** `max-age=63072000; includeSubDomains` whenever the public URL is https. *Evidence:
  `test_app.py::test_hsts_only_with_https_base_url`.*
- **CSP** on every response: `default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none';
  frame-ancestors 'none'; form-action 'self'`, `img-src` adds only the object store's origin; plus `nosniff`,
  `Referrer-Policy: strict-origin-when-cross-origin`, `Cross-Origin-Opener-Policy: same-origin`, `Permissions-Policy`.
  `style-src` allows `'unsafe-inline'` (Radix injects styles; scripts stay strict). Paddle.js runs on its own page under
  its own CSP (D-037). *Evidence: `test_app.py::test_healthz_has_request_id_and_security_headers`.*
- **App ↔ database**: F1 — `sslmode=verify-full` in the Cloud with the RDS CA bundle. **App ↔ Valkey**: `rediss://`
  (ElastiCache in-transit encryption + auth token). **App ↔ SMTP**: STARTTLS / TLS with certificate verification
  (`ssl.create_default_context`). **App ↔ providers, webhooks, Paddle, OIDC**: https (webhooks: https required unless a
  self-hoster allows private networks, D-031). **ALB ↔ tasks**: plain HTTP inside the VPC's private subnets (security
  group: the ALB only).

### Secrets at rest: envelope encryption, rotation

- Per-value data key (AES-256-GCM) bound to the row's context, wrapped by the master key (self-host) or **AWS KMS**
  (D-043, `DOCEXTRACT_KMS_KEY_ARN`, the Cloud's Terraform default). Columns: TOTP secrets, webhook secrets (current and
  previous), BYO storage options, BYO LLM keys. `docextract rotate-keys` re-wraps onto a new master key, onto KMS, or
  between KMS keys (`ReEncrypt`); doctor reports values under previous or unknown keys and round-trips KMS. *Evidence:
  `test_security.py`, `test_rotation.py`, `test_kms.py` (fake KMS with real AES, botocore request shapes).*
- Hashed, never stored: passwords (argon2id, argon2-cffi defaults), API keys and SCIM tokens (SHA-256, prefix lookup,
  constant-time compare), session and email tokens. Platform secrets (`SECRET_KEY`, provider keys, Paddle keys) live in
  the environment — Secrets Manager in the Cloud, never in task definitions (*evidence: the Terraform test "secrets come
  from Secrets Manager"*).
- Backups contain ciphertext only: the drill proves every stored secret decrypts after a restore *with the key* — the
  master key / KMS key is part of the backup plan ([backup-restore.md](backup-restore.md)).

### Upload safety

| Control | Implementation | Evidence |
|---|---|---|
| Magic-byte sniffing (declared type ignored) | `extractions/sniff.py` | `test_ingest_units.py::test_sniff` |
| 20 MB, 10 pages, streaming (never buffered whole) | `extractions/upload.py` (`MAX_FILE_BYTES`, `MAX_PAGES`) | `test_extractions_upload.py` |
| Pillow `MAX_IMAGE_PIXELS` = 60 MP (+ explicit check) | `pipeline/preprocess.py` | `test_preprocess.py` |
| PDF render caps: 200 DPI, long edge 2,000 px, PDFium under one lock | `pipeline/preprocess.py`, `pdf.py` | `test_preprocess.py` |
| File names sanitized | `upload.sanitize_file_name` | `test_ingest_units.py` |
| Originals never inline from the app origin: `Content-Disposition: attachment`, signed five-minute links (BYO buckets stream through `/files/byo/<token>`) | `storage/` | `test_storage.py`, `test_byo_storage.py` |
| Encrypted / corrupt PDFs fail with exact codes | pipeline | `test_pipeline.py` |
| Prompt injection inside documents | delimited sections, defused delimiters, rules validation | eval case `05-prompt-injection-in-document`, `injected-instructions` seed |

### Outbound requests only to configured endpoints

| Destination | Control |
|---|---|
| LLM providers | `llm.yaml` (operator); organizations' own `base_url`: SSRF guard at save **and every connection** (F3) |
| Customers' webhook URLs | `webhooks/sender.py` only: resolve, check every address, pin, no redirects, no proxies, 10 s (D-032); `test_webhook_ssrf.py` |
| Organizations' buckets | SSRF guard at save and open, option allow-list (D-042); F10 |
| Paddle, SMTP/SES, OIDC issuers | fixed or operator-configured URLs |
| DNS (domain verification) | dnspython TXT lookups, 5 s |
| SAML IdPs | none: IdP metadata is pasted, never fetched |

In the Cloud, task egress is HTTPS (443) and SMTP (587) only (Terraform security group; the open CIDR is accepted
because providers and customers' receivers have no fixed addresses).

### RLS, audit log, rate limits, login throttling, optional 2FA

- **Row-Level Security** on every tenant and user-owned table, forced; the app role owns nothing and can't bypass it;
  now without BYPASSRLS anywhere (F2). *Evidence: `test_rls.py` (deliberately unscoped queries, cross-tenant writes,
  the admin role through its policies only), `test_rls_identity.py`, doctor checks `rls.app_role` (also refuses an app
  role inside a table-owning role), `rls.tenant_tables`, `rls.admin_role`.*
- **Audit log**: insert-only for the app role at user level; organization events, operator actions in the
  organization's own log (D-039); export in ee. *Evidence: `test_orgs.py`, `test_admin.py`, `test_ee_audit_export.py`.*
- **Rate limits**: per organization and bucket (`default` / `upload` / `poll`, plan-adjustable), per client IP for
  unauthenticated calls, login and email throttles, sign-ups per IP per day with billing; Valkey or Postgres; in the
  Cloud also the WAF's per-IP limits (all requests, and the auth endpoints). Client IPs behind CloudFront are resolved
  right-to-left through trusted proxies (D-043). *Evidence: `test_ratelimit.py`, `test_auth.py`, Terraform test.*
- **2FA**: TOTP with recovery codes; organizations can require it. *Evidence: `test_totp.py`, `test_org_security.py`.*
- **Sessions**: server-side, `__Host-` cookies, `Secure; HttpOnly; SameSite=Lax`, CSRF token on state-changing internal
  calls, 12 h idle / 30 days absolute. *Evidence: `test_auth.py`, `test_csrf.py`.*

### Supply chain; container images

- §10.7: no LLM meta-router, no PyMuPDF, no pillow-heif (`test_supply_chain.py` against `uv.lock`); hash-pinned
  `uv.lock`, `npm ci`; every direct dependency's licence listed (`scripts/check_licences.py`); GitHub Actions pinned by
  commit SHA, tool images by digest; Dependabot with a 3-day cooldown.
- **Images**: UID 10001, read-only root filesystem with a tmpfs `/tmp` (Compose, Helm, ECS), slim Debian base pinned by
  digest, no build tools or Node in the runtime image. *Evidence: CI `docker` (`scripts/smoke-image.sh` runs it
  read-only and non-root), Terraform test "UID 10001 on a read-only root filesystem".*
- **SBOM per release, signed images**: the release workflow attaches an SPDX SBOM (syft) and BuildKit's SBOM and SLSA
  provenance, signs images and the Helm chart with cosign (keyless); fixable HIGH/CRITICAL vulnerabilities stop it
  ([releasing.md](releasing.md)). *Evidence: the PR job builds the SBOM from the CI image; local dry run against a
  registry (sign, attest, verify).*

### Data sent to LLM providers

Documented in [subprocessors.md](../subprocessors.md): what is sent (page images and text of the document, the
template's schema), retention per provider, `store: false` on OpenAI's Responses API, no training on API data, and the
alternatives — an organization's own keys (BYO LLM, keys only) and local OpenAI-compatible models (vLLM, Ollama).

### SECURITY.md

Present with a private reporting channel (GitHub security advisories), response targets and scope; F11 (legal review).

## Residual risks and recommendations

- Apply the Terraform in a sandbox account before launch (not done: no AWS account in M11, D-043) — quotas, SES
  production access, CloudFront propagation.
- Move the base image to Debian 13 (trixie) when convenient: 45 vs 63 known HIGH/CRITICAL (all unfixed upstream) in
  the slim base on 2026-10-02.
- An external penetration test before handling customer production data; schedule it after the first apply.
