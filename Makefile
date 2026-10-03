# DocExtract developer commands. `make help` lists them. See CLAUDE.md → Commands.
SHELL := /bin/bash
.DEFAULT_GOAL := help

COMPOSE_TEST := docker compose -f deploy/docker-compose.test.yml
OASDIFF_IMAGE := tufin/oasdiff:v1.32.1@sha256:3b14fe0112e5d1bf862f91ab234a4bcd161a3f399e98f8b0b665ce70857694ac
API_BASE ?= origin/master
FRONTEND := cd frontend &&
PIP_AUDIT := uvx pip-audit==2.10.1

.PHONY: help setup dev down test test-db test-db-down test-backend test-frontend test-community \
        test-docker test-e2e coverage lint fmt typecheck openapi api-diff migrate smoke smoke-image audit

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

setup: ## Install Python (uv, Python 3.12) and frontend dependencies
	uv sync --all-packages
	$(FRONTEND) npm ci

dev: ## Start the dev stack: Postgres, app (all, hot reload), Vite, Mailpit
	docker compose up --build

down: ## Stop the dev stack
	docker compose down

test: test-backend test-frontend ## Run backend and frontend tests

test-db: ## Start the throwaway test services: Postgres 55432 (+ TLS-only 55433), SeaweedFS S3 58333, Valkey 56379
	uv run python scripts/make_test_tls.py
	$(COMPOSE_TEST) up -d --wait postgres-test postgres-tls-test s3-test valkey-test

test-db-down: ## Remove the test services
	$(COMPOSE_TEST) down -v

test-backend: test-db ## Backend tests (pytest) against the test Postgres
	uv run pytest

test-frontend: ## Frontend tests (vitest)
	$(FRONTEND) npm test

test-e2e: test-db ## Playwright: review, template builder and billing flows against `docextract all` (builds the SPA)
	$(FRONTEND) npm run build && npx playwright install chromium && npm run test:e2e

test-community: test-db ## Core tests on a copy of the repo with ee/ deleted
	sh scripts/test-community.sh

test-docker: ## Backend tests inside the dev image (Tesseract included)
	uv run python scripts/make_test_tls.py
	$(COMPOSE_TEST) --profile docker run --rm --build tests

coverage: test-db ## Backend tests with coverage + the per-package 80% gate
	uv run pytest --cov --cov-report=term --cov-report=json
	uv run python scripts/check_coverage.py

lint: ## Lint and format checks (ruff, eslint, prettier)
	uv run ruff check .
	uv run ruff format --check .
	$(FRONTEND) npm run lint && npm run format:check

fmt: ## Auto-format (ruff, prettier)
	uv run ruff format .
	uv run ruff check --fix .
	$(FRONTEND) npm run format

typecheck: ## Type checks (mypy strict, tsc)
	uv run mypy
	$(FRONTEND) npm run typecheck

openapi: ## Regenerate openapi/*.json, the template meta-schema and the frontend API client
	uv run python -m docextract.openapi_export
	uv run python -m docextract.templates.metaschema
	$(FRONTEND) npm run gen:api

api-diff: ## Breaking changes in openapi/public.json vs $(API_BASE) (oasdiff, as in CI)
	@mkdir -p .api-diff && git show $(API_BASE):openapi/public.json > .api-diff/base.json
	docker run --rm -v "$(CURDIR)/.api-diff:/base:ro" -v "$(CURDIR)/openapi:/head:ro" $(OASDIFF_IMAGE) \
		breaking /base/base.json /head/public.json --fail-on ERR

migrate: ## Apply migrations to the dev database
	docker compose run --rm migrate

smoke: ## docker compose up from scratch, check API + Vite, tear down
	bash scripts/smoke-compose.sh

audit: ## Supply chain: lockfile, pip-audit, npm audit, licence list
	uv lock --check
	uv export --locked --all-packages --no-dev --no-emit-workspace --format requirements-txt --output-file /tmp/docextract-requirements.txt --quiet
	$(PIP_AUDIT) --strict --disable-pip --require-hashes -r /tmp/docextract-requirements.txt
	$(FRONTEND) npm audit --omit=dev
	uv run python scripts/check_licences.py
