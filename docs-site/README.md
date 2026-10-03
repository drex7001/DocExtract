# docs-site

Product documentation (Markdown). The API reference itself is served by every instance at `/docs`.

| Guide | |
|---|---|
| [api.md](api.md) | Public API quick start: keys, upload, polling, retention, idempotency, rate limits, errors |
| [dashboard.md](dashboard.md) | The dashboard: review workflow and shortcuts, re-runs, uploads, export, quality and usage, processing and retention settings, billing |
| [templates.md](templates.md) | Built-in templates, the builder (fields, rules, RE2 patterns), drafts and versions, test on sample, automatic classification |
| [webhooks.md](webhooks.md) | Events, payload, signature verification (Python, Node, PHP), retries, rotation, per-upload URLs, private networks |
| [llm.md](llm.md) | LLM providers and keys, routes and fallback, local models, cost cap, certification, `docextract eval`, organizations' own keys, metrics and traces |
| [storage.md](storage.md) | Storage backends (local, S3-compatible, GCS, Azure), presigned URLs, the SeaweedFS profile, organizations' own buckets |
| [authentication.md](authentication.md) | Sign-in, 2FA, OIDC providers, sessions |
| [roles.md](roles.md) | Organization roles, custom roles and what each can do |
| [billing.md](billing.md) | Plans and their limits, page credits and the ledger, plan changes, Paddle setup, the fake provider |
| [operator.md](operator.md) | The operator console: business and operations figures, impersonation, credits, plans, re-queue, kill-switch, licence, domains |
| [self-hosting.md](self-hosting.md) | Docker Compose (with Caddy for HTTPS), Kubernetes (Helm), database roles and TLS (`bootstrap-db` for managed PostgreSQL), monitoring and alerts, backups |
| [upgrading.md](upgrading.md) | Upgrade procedure and per-version notes |
| [licensing.md](licensing.md) | Editions, Enterprise licence keys, seats and expiry |
| [sso.md](sso.md) | Verified domains and SAML single sign-on (Okta, Entra ID, Google), requiring SSO |
| [scim.md](scim.md) | SCIM 2.0 provisioning and group-to-role mapping |
| [licences.md](licences.md) | Every direct dependency and its licence |
| [subprocessors.md](subprocessors.md) | What reaches LLM providers, their terms, keeping documents in-house, the Cloud's subprocessors |
| [ops/](ops/README.md) | Operations: alerts and runbooks (provider outage, queue backlog, database, storage, credential rotation, backup and restore), releasing, load testing, the security review |

The Cloud on AWS: [deploy/terraform/aws](../deploy/terraform/aws/README.md).
