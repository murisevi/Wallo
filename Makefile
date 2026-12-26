# The optimized application: a separate project, with its own images and database.
PROD = docker compose -f docker-compose.prod.yml

.PHONY: up down logs tools prod-up prod-down prod-logs prod-ps backend-shell db-shell migrate check-python \
	test-backend test-backend-fast test-frontend typecheck typecheck-fast \
	lint lint-backend format-check lint-frontend format

# Tests and linters run on the host: the Docker images do not ship pytest/ruff.
# Activate the backend venv first, or pass PYTHON as an absolute path.
# All Python commands, including the version check, run from Backend/.
PYTHON ?= python

# ── Development (hot reload) ──
up:
	docker compose up -d

# Development plus pgAdmin (http://localhost:5050).
tools:
	docker compose --profile tools up -d

# Keeps the database. Deleting volumes is documented in README.md.
down:
	docker compose --profile tools down

logs:
	docker compose logs -f backend

# ── Production mode on this machine (https://localhost:3000) ──
# Both modes use port 3000: run "make down" first.
prod-up:
	$(PROD) up -d --build --wait

# Keeps its database.
prod-down:
	$(PROD) down

prod-logs:
	$(PROD) logs -f backend frontend nginx

prod-ps:
	$(PROD) ps

# ── Tools ──
backend-shell:
	docker compose exec backend bash

db-shell:
	docker compose exec db psql -U wallo -d wallo

migrate:
	docker compose exec backend alembic upgrade head

check-python:
	@cd Backend && "$(PYTHON)" -c "import sys; sys.exit('Wallo needs Python 3.12+, got ' + sys.version.split()[0] if sys.version_info < (3, 12) else 0)"

# Full checks: run these before considering a change done.
test-backend: check-python
	cd Backend && "$(PYTHON)" -m pytest tests/ -v --cov=app

test-frontend:
	cd frontend && npm test

typecheck:
	cd frontend && npm run typecheck

# Read-only. "make -k lint" shows every report even if an earlier one fails.
lint: lint-backend format-check lint-frontend

lint-backend:
	cd Backend && "$(PYTHON)" -m ruff check app/ tests/

format-check:
	cd Backend && "$(PYTHON)" -m ruff format --check app/ tests/

lint-frontend:
	cd frontend && npm run lint

# Fast checks: feedback while editing, they do not replace the full ones.
# Example: make test-backend-fast T=tests/goals
test-backend-fast: check-python
	$(if $(T),,$(error Set T, e.g. make test-backend-fast T=tests/goals))
	cd Backend && "$(PYTHON)" -m pytest $(T)

typecheck-fast:
	cd frontend && npm run typecheck:fast

# Modifies source files.
format:
	cd Backend && "$(PYTHON)" -m ruff check app/ tests/ --fix
	cd Backend && "$(PYTHON)" -m ruff format app/ tests/
