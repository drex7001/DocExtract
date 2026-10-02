# Changelog

All notable changes. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[semantic versioning](https://semver.org). Upgrade notes: [docs-site/upgrading.md](docs-site/upgrading.md).

## [Unreleased]

### Added

- Hardening and Cloud (M11): Terraform for DocExtract Cloud on AWS (ECS Fargate, RDS, S3, ElastiCache, KMS, SES,
  CloudFront with WAF, alarms); a release pipeline publishing signed multi-arch images (full and community) with SBOMs
  and the Helm chart on GHCR; Prometheus alerting rules (and a `PrometheusRule` in the chart) linked to runbooks in
  `docs-site/ops/`; a public status page; the §17 security review; load-test and backup/restore drill scripts (CI).
- AWS KMS envelope encryption (`DOCEXTRACT_KMS_KEY_ARN`), moved onto by `docextract rotate-keys`.
- `docextract bootstrap-db`: the database roles and database on a managed PostgreSQL, as its master user.
- Database TLS for both drivers (`sslmode=verify-full`, `DOCEXTRACT_DATABASE_CA_CERT_PEM`).
- The scheduler can publish queue depth to CloudWatch (Embedded Metric Format) for ECS autoscaling.
- Disposable email domains refused at sign-up when billing is on.
- Self-host packaging: the `caddy` Compose profile (automatic HTTPS), a Helm chart (api, worker with KEDA autoscaling,
  scheduler, ingress, HPA, PDB, PodMonitor), a Grafana dashboard, self-hosting and upgrade guides.
- Editions: Enterprise licence keys (Ed25519, verified offline; seats and expiry warn, 14-day grace) unlocking the
  `ee/` features; the `ee/` plugin's own migration branch.
- Organizations' own storage bucket (S3, GCS, Azure; probed, encrypted, documents stay where written) and LLM keys
  (OpenAI, Anthropic, Gemini; tested, used for every route entry of their provider type, optionally exclusively).
- The BYO-LLM add-on (a discount on the subscription for organizations paying their own LLM tokens).
- Enterprise: verified email domains, SAML single sign-on (with enforcement and break-glass owners), SCIM 2.0
  provisioning with group-to-role mapping, audit-log export (CSV, JSON Lines), custom roles.
- Organizations can require two-factor authentication.
- `docextract migrate --check`; `docextract migrate` serializes concurrent runs with an advisory lock.
- `SECURITY.md`, `CONTRIBUTING.md`; placeholder `CLA.md` and `TRADEMARK.md` (pending legal review).

### Changed

- The admin database role no longer needs `BYPASSRLS` (migration `0011`, D-043).

### Security

- Organizations' own LLM gateway URLs are SSRF-checked at every connection (DNS rebinding).
- Outbound URLs (webhooks) and signed file links are kept out of logs; no `server` banner.

### Before

The milestones before self-host packaging (foundation, identity, storage and ingest, the pipeline and LLM router,
webhooks, the dashboard, templates, billing, dashboards) are described in [PROGRESS.md](PROGRESS.md).
