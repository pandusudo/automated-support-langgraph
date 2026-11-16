.DEFAULT_GOAL := help

UV ?= uv
HOST ?= 0.0.0.0
PORT ?= 8000
IMAGE ?= campaignguard-api:local
PYTEST_ARGS ?= -q
COMPOSE_FILE ?= ../docker-compose.yml

export PYTHONPATH := $(CURDIR)/src$(if $(PYTHONPATH),:$(PYTHONPATH))

.PHONY: help install run serve build test lint format typecheck check db up down logs

help: ## Show available commands
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  %-12s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: ## Install dependencies including development tools from uv.lock
	$(UV) sync --locked --group dev

run: ## Run the API locally with auto-reload (requires PostgreSQL and DATABASE_URL)
	TYPER_STANDARD_TRACEBACK=1 $(UV) run --locked fastapi dev src/main.py --host $(HOST) --port $(PORT)

serve: ## Run the API locally without auto-reload
	TYPER_STANDARD_TRACEBACK=1 $(UV) run --locked fastapi run src/main.py --host $(HOST) --port $(PORT)

build: ## Build the production API Docker image (override IMAGE to change the tag)
	docker build -f Dockerfile -t $(IMAGE) .

test: ## Run pytest (override PYTEST_ARGS to select tests)
	$(UV) run --locked pytest $(PYTEST_ARGS)

lint: ## Check lint rules and formatting without changing files
	$(UV) run --locked ruff check src tests
	$(UV) run --locked ruff format --check src tests

format: ## Format Python code and tests
	$(UV) run --locked ruff format src tests

typecheck: ## Run mypy against the API source
	$(UV) run --locked mypy src

check: lint typecheck test ## Run lint, formatting, type checking, and tests

db: ## Start only PostgreSQL for local API development
	docker compose -f $(COMPOSE_FILE) up -d db

up: ## Build and start the existing Docker Compose stack (db, api, web)
	docker compose -f $(COMPOSE_FILE) up -d --build

down: ## Stop the Compose stack while preserving database volumes
	docker compose -f $(COMPOSE_FILE) down

logs: ## Follow the API container logs
	docker compose -f $(COMPOSE_FILE) logs -f api

.PHONY: migrate migration migration-status
migrate: ## Apply pending application and checkpoint migrations
	$(UV) run --locked python -m config.migrations upgrade

migration: ## Generate a migration candidate (MESSAGE required; review before committing)
	$(UV) run --locked alembic revision --autogenerate -m "$(MESSAGE)"

migration-status: ## Show application database revision
	$(UV) run --locked python -m config.migrations status

.PHONY: dispatch-once
dispatch-once: ## Publish one batch of email outbox entries to Redis (no worker)
	$(UV) run --locked python -m jobs.dispatcher --once

.PHONY: worker dispatcher
worker: ## Run Celery prefork slots (CELERY_WORKER_CONCURRENCY defaults to 4)
	$(UV) run --locked celery -A jobs.tasks:app worker --pool=prefork --queues=inbound_email --loglevel=INFO

dispatcher: ## Continuously publish committed outbox entries
	$(UV) run --locked python -m jobs.dispatcher --loop

.PHONY: recover-once reconciler
recover-once: ## Inspect stale jobs and requeue safely once
	$(UV) run --locked python -m jobs.recovery recover --once

reconciler: ## Recover stale jobs every minute without invoking graph nodes
	$(UV) run --locked python -m jobs.recovery recover --loop

.PHONY: email-stats
email-stats: ## Show durable email backlog and recovery counts (no email content)
	$(UV) run --locked python -m jobs.recovery stats
