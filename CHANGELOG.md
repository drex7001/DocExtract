# Changelog

All notable changes. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[semantic versioning](https://semver.org). Upgrade notes: [docs-site/upgrading.md](docs-site/upgrading.md).

## [Unreleased]

### Added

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

### Before

The milestones before self-host packaging (foundation, identity, storage and ingest, the pipeline and LLM router,
webhooks, the dashboard, templates, billing, dashboards) are described in [PROGRESS.md](PROGRESS.md).
