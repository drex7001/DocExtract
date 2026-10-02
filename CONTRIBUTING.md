# Contributing to DocExtract

Thank you for helping. Bug reports, documentation fixes, new built-in templates and code are all welcome.

## Before you start

- **Discuss larger changes first** in an issue: the architecture ([ARCHITECTURE.md](ARCHITECTURE.md)) is a
  specification, and [CLAUDE.md](CLAUDE.md) records the decisions taken since (the "Decisions log").
- **Sign the CLA** ([CLA.md](CLA.md)) — the CLA assistant asks on your first pull request. It lets the project keep
  offering the core under the AGPL and `ee/` under a commercial licence.
- Security issues: [SECURITY.md](SECURITY.md), never a public issue.
- Good first contributions: built-in templates (`templates/builtin/*.json`, with rule test vectors in
  `templates/rule_tests.json`), documentation, and issues labelled `good first issue`.

## Development setup

Prerequisites: [uv](https://docs.astral.sh/uv/) ≥ 0.11, Docker with Compose v2.20+, Node ≥ 22.

```sh
make setup        # Python 3.12 environment (uv) + npm ci
make dev          # PostgreSQL, the app with hot reload, Vite, Mailpit: http://localhost:5173
make test-db      # test PostgreSQL, SeaweedFS and Valkey for the backend tests
make test         # backend (pytest) + frontend (vitest)
make lint         # ruff, ESLint, Prettier
make typecheck    # mypy (strict) + tsc
make help         # everything else
```

`docker compose exec app docextract create-admin --demo` creates a demo organization (`owner@example.com` /
`password`). Without an LLM key the pipeline uses the Fake provider — no costs.

## Making a change

- One topic per pull request, small commits with conventional prefixes (`feat:`, `fix:`, `docs:`, `test:`, `build:`,
  `ci:`, `chore:`).
- Tests prove behaviour: backend tests run against a real PostgreSQL with row-level security on; UI changes come with
  Vitest tests (`src/test/render.tsx`); flows that cross both with Playwright (`frontend/e2e/`).
- Follow the conventions in [CLAUDE.md → Conventions](CLAUDE.md): money is `Decimal`, tenant data only in a tenant
  transaction, LLM calls only through the router, storage only through `BlobStore`, settings only from `DOCEXTRACT_*`.
- The public API (`openapi/public.json`) only grows: `make openapi` regenerates the specs and the frontend client;
  `make api-diff` must report no breaking change.
- New dependencies: check the licence (AGPL- and commercial-compatible), add it to
  [docs-site/licences.md](docs-site/licences.md), and say why in the pull request. Forbidden: PyMuPDF, LLM
  meta-routers such as LiteLLM, pillow-heif, MinIO in the default Compose files.
- Core never imports `ee/` (`ruff` and a test enforce it): the community build with `ee/` deleted must pass
  (`make test-community`).
- Prompts are versioned files (`pipeline/prompts/*_NNN.md`); changing one needs an evaluation run (`docextract eval`).

CI runs lint, types, the backend and community test suites, the frontend, Playwright, the supply-chain audit, the
Docker image, `docker compose up` from a clean clone, the Helm chart on kind and the Caddy profile. A maintainer
reviews and merges.

## Code of conduct

Be kind and assume good faith. Harassment or discrimination of any kind isn't tolerated; maintainers may remove
comments, commits or contributors that don't respect this.
