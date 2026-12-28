# The optimized application: a separate project, with its own images and database.
# "-p" wins over a COMPOSE_PROJECT_NAME left in the terminal or in .env.
PROD = docker compose -p wallo-prod -f docker-compose.prod.yml
# Completely isolated offline demo with synthetic banks, IBKR, and ECB rates (T2.2).
# "--env-file /dev/null" keeps Compose from reading .env, which has the real settings.
DEMO_PROJECT ?= wallo-demo
DEMO = docker compose --env-file /dev/null -p "$(DEMO_PROJECT)" -f docker-compose.demo.yml

.PHONY: up down logs tools demo demo-down demo-reset check-demo-project \
	prod-up prod-down prod-logs prod-ps prod-admin-password \
	backend-shell db-shell migrate check-python copia \
	guardia-test permisos-test infra-test \
	test-backend test-backend-fast test-frontend typecheck typecheck-fast \
	lint lint-backend format-check lint-frontend format

# Tests and linters run on the host: the Docker images do not ship pytest/ruff.
# Activate the backend venv first, or pass PYTHON as an absolute path.
# All Python commands, including the version check, run from Backend/.
PYTHON ?= python

# ── Development (hot reload) ──
up:
	docker compose up -d

# Development plus pgAdmin (http://127.0.0.1:5050). It needs PGADMIN_DEFAULT_PASSWORD in
# .env: without it, only pgAdmin stops, and "docker compose logs pgadmin" says why.
tools:
	docker compose --profile tools up -d

# Keeps the database. Deleting volumes is documented in README.md.
down:
	docker compose --profile tools down

logs:
	docker compose logs -f backend

# ── Isolated synthetic demo (https://localhost:3100, zero external egress) ──
demo: check-demo-project
	$(DEMO) up -d --build --wait

# Keeps its database.
demo-down: check-demo-project
	$(DEMO) down

# Deletes its database: the next "make demo" starts from zero.
demo-reset: check-demo-project
	$(DEMO) down -v

# So that "demo-reset" can never delete the volumes of another project.
check-demo-project:
	$(if $(strip $(DEMO_PROJECT)),,$(error DEMO_PROJECT is empty))
	$(if $(filter-out wallo-demo wallo-demo-%,$(DEMO_PROJECT)),$(error DEMO_PROJECT must be wallo-demo or start with wallo-demo-))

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

# Asks for a new password for the administrator of the database. Only needed when the
# volume is older than POSTGRES_PASSWORD: see docker-compose.prod.yml.
prod-admin-password:
	$(PROD) exec db psql -X -U wallo -d wallo -c '\password'

# ── Tools ──
backend-shell:
	docker compose exec backend bash

db-shell:
	docker compose exec db psql -U wallo -d wallo

# In its own container, which only receives the database. "--build" includes the
# migrations written since the last time.
migrate:
	docker compose run --rm --build migrate

# Encrypted backup (T2.5), to the file BACKUP_OUT and with the key file BACKUP_KEY.
# The tool reads BACKUP_DB_URL from the environment. It has a password, so "make" does not
# print it and rejects it as an argument, where the other users of the machine can see it.
#   read -rs BACKUP_DB_URL && export BACKUP_DB_URL
#   make copia BACKUP_OUT=/outside/the/repository/wallo.copia BACKUP_KEY=/another/place/key
copia: check-python
	$(if $(findstring command line,$(origin BACKUP_DB_URL)),$(error Export BACKUP_DB_URL instead of passing it as an argument))
	@test -n "$$BACKUP_DB_URL" || { echo "Export BACKUP_DB_URL first" >&2; exit 2; }
	$(if $(BACKUP_OUT),,$(error Set BACKUP_OUT))
	$(if $(BACKUP_KEY),,$(error Set BACKUP_KEY))
	@"$(PYTHON)" -m tools.copia.copia backup --output "$(BACKUP_OUT)" --key "$(BACKUP_KEY)"

guardia-test:
	"$(PYTHON)" -m tools.guardia.probar

permisos-test:
	"$(PYTHON)" -m tools.permisos.probar_permisos

# Compose, make, nginx and image inputs, without starting anything. Needs PyYAML.
infra-test:
	"$(PYTHON)" nginx/probar_infra.py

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
