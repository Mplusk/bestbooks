SHELL := /bin/bash
.PHONY: setup dev lint typecheck test test-integration test-e2e test-live evals build migrate seed-demo doctor backup restore-check sync-models

DC = docker compose --env-file .env -f compose.yaml -f compose.dev.yaml
PY = cd apps/api && uv run --extra test
WEB = cd apps/web && pnpm
PROVIDER ?= mixed

setup:
	python3 scripts/setup_local.py
	cd apps/api && uv sync --frozen --extra test
	$(WEB) install --frozen-lockfile

dev:
	$(DC) up -d --wait postgres redis
	$(DC) --profile tools run --rm migrate
	$(DC) up -d --build web api worker scheduler dev-tls

lint:
	$(PY) ruff check --select E9,F63,F7,F82 src tests
	$(WEB) exec tsc --noEmit

typecheck:
	$(WEB) exec tsc --noEmit
	$(PY) python -m compileall -q src

test:
	$(PY) pytest -q
	$(WEB) test

test-integration:
	@test -n "$$BOOKFACTORY_TEST_POSTGRES" && test -n "$$BOOKFACTORY_TEST_REDIS" || (echo 'Set the dedicated PostgreSQL and Redis integration URLs'; exit 2)
	$(PY) pytest tests/test_postgres_integration.py -q

test-e2e:
	$(WEB) build
	cd apps/web && node e2e/smoke.mjs

test-live:
	$(DC) --profile tools run --rm cli test-live --provider $(PROVIDER)

evals:
	cd apps/api && DATABASE_URL=sqlite:// uv run python -m bookfactory.cli evals --group formal

build:
	$(DC) build api web

migrate:
	$(DC) --profile tools run --rm migrate

seed-demo:
	$(DC) --profile tools run --rm cli seed-demo

doctor:
	$(DC) --profile tools run --rm cli doctor

backup:
	systemctl start bestbooks-backup.service

restore-check:
	systemctl start bestbooks-restore-drill.service

sync-models:
	$(DC) --profile tools run --rm cli sync-models

