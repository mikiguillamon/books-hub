DEV = docker compose -f compose.yaml -f compose.dev.yaml
PY = uv run --frozen --env-file .env python
.PHONY: init dev test live stop backup-check lint check-dev
init:
	uv sync --locked
	uv run --frozen python scripts/init_dev.py
check-dev:
	@grep -Fxq 'COMPOSE_PROJECT_NAME=personal-library-dev' .env && test "$${COMPOSE_PROJECT_NAME:-personal-library-dev}" = personal-library-dev
dev: check-dev
	$(DEV) up --build --force-recreate -d --wait --wait-timeout 300
	$(PY) -m tests.live_cwa --bootstrap-only
test:
	uv run --frozen pytest -q
lint:
	uv run --frozen ruff check src scripts tests backup
	uv run --frozen ruff format --check src scripts tests backup
	docker compose config -q
	$(DEV) config -q
live: check-dev
	mkdir -p .audit
	$(PY) -m tests.live_cwa --corpus
	uv run --frozen python -m tests.live_edge
	uv run --frozen python -m tests.live_private
	$(PY) -m tests.live_mcp
	$(PY) -m tests.live_delivery
	uv run --frozen python -m tests.live_shelfmark
	uv run --frozen python -m tests.live_recovery
backup-check:
	tests/ops.sh
stop: check-dev
	$(DEV) stop
