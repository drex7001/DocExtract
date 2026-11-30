# DocExtract

Open-source document extraction platform: upload invoices and other business documents, get back
validated JSON that matches a schema you control, review exceptions, and receive results by API,
webhook or export. Runs as a hosted SaaS or self-hosted with Docker Compose.

> Status: pre-release (self-host packaging done; hardening and the cloud launch next). See [PROGRESS.md](PROGRESS.md).

- Architecture and specification: [ARCHITECTURE.md](ARCHITECTURE.md)
- Product documentation: [docs-site/](docs-site/README.md) — start with [self-hosting](docs-site/self-hosting.md)
  and the [API quick start](docs-site/api.md)
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md) · security reports: [SECURITY.md](SECURITY.md) · changes:
  [CHANGELOG.md](CHANGELOG.md)
- Contributor/agent guide, commands and decisions: [CLAUDE.md](CLAUDE.md)

## Video demo

A 53-second, captioned overview of document upload, validation and review.

https://github.com/user-attachments/assets/26a60ca4-4915-40f6-991a-f222499b3932

## Self-hosting

```sh
cp deploy/.env.example deploy/.env   # fill in the secrets
docker compose -f deploy/docker-compose.yml --env-file deploy/.env --profile caddy up -d   # HTTPS via Caddy
```

Kubernetes: the Helm chart in `deploy/helm/docextract`. Details: [docs-site/self-hosting.md](docs-site/self-hosting.md).

## Quick start (development)

```sh
docker compose up --build
# API  http://localhost:8000/healthz
# SPA  http://localhost:5173 (Vite dev server)
# Mail http://localhost:8025 (Mailpit)
```

## Licence

The core is licensed under the [GNU AGPL-3.0](LICENSE). The `ee/` directory is under a separate
commercial licence ([LICENSE-EE](LICENSE-EE)). Deleting `ee/` leaves a fully working community build; editions and
licence keys: [docs-site/licensing.md](docs-site/licensing.md). Trademark: [TRADEMARK.md](TRADEMARK.md).
