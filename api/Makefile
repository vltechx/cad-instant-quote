# cad-instant-quote API: common commands. Run `make` or `make help` to list them.
# Uses the project's .venv directly, so no need to activate it first.

VENV   := .venv
PY     := $(VENV)/bin/python
PYTHON ?= python3.12  # Lambda runs 3.12, so develop on the same version
PORT   ?= 8000

-include .env  # optional locally; deploy reads the Google sign-in settings, CLIENT_ORIGINS and ALARM_EMAIL from it
CLIENT_ORIGINS ?= http://localhost:5173
RESERVED_CONCURRENCY ?= 2
DAILY_FILE_LIMIT ?= 20
DAILY_QUOTE_LIMIT ?= 50

.DEFAULT_GOAL := help
.PHONY: help venv install install-step run test test-unit test-integration test-e2e coverage typecheck auth-prefix build deploy delete clean

help:  ## List the commands
	@grep -hE '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  make %-17s %s\n", $$1, $$2}'

venv: $(PY)  ## Create .venv (first time only)

$(PY):
	$(PYTHON) -m venv $(VENV)

install: venv  ## Install packages (app + dev)
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -r requirements-dev.txt

install-step: install  ## Optional: add STEP support (build123d / Open CASCADE, ~700 MB)
	$(PY) -m pip install -q -r requirements-step.txt

run:  ## Start the API locally with auto-reload, then open http://localhost:8000/docs
	$(PY) -m uvicorn app.main:app --reload --port $(PORT) $(if $(wildcard .env),--env-file .env)

test: typecheck  ## Type-check, then run all the tests (no AWS needed)
	$(PY) -m pytest -q

test-unit:  ## Unit tests only: pure functions (geometry, pricing, models, hashing...)
	$(PY) -m pytest -q -m unit

test-integration:  ## Integration tests: API routes, workers, AWS wrappers with moto
	$(PY) -m pytest -q -m integration

test-e2e:  ## End-to-end test: register, upload, analyze, quote, ready (local mode)
	$(PY) -m pytest -q -m e2e

coverage:  ## All tests with a coverage report per module (HTML in htmlcov/)
	$(PY) -m pytest -q --cov --cov-report=term --cov-report=html

typecheck:  ## Strict type check with mypy (like tsc --noEmit)
	$(PY) -m mypy

auth-prefix:  ## Print a random Cognito login domain prefix for AUTH_DOMAIN_PREFIX in .env
	@$(PY) -c "import secrets; print(f'AUTH_DOMAIN_PREFIX=cad-quote-{secrets.token_hex(4)}')"

build:  ## Build for Lambda (needs Docker running)
	sam build

# AllowedEmails, WebAppOrigin, AlarmEmail and UnlimitedTenants are always passed, quoted so an empty value works: SAM keeps
# the previous value of a parameter that is left out, so emptying one in .env would otherwise change nothing.
deploy: test build  ## Test, build, then deploy to AWS (shows the change set and asks first)
	@test -n "$(GOOGLE_CLIENT_ID)" -a -n "$(GOOGLE_CLIENT_SECRET)" -a -n "$(AUTH_DOMAIN_PREFIX)" || \
		{ echo "Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and AUTH_DOMAIN_PREFIX in .env first (README: Sign-in)."; exit 1; }
	@test -n "$(ALLOWED_EMAILS)" || echo "Note: ALLOWED_EMAILS is empty in .env, so anyone Google lets through can sign in (daily limits: $(DAILY_FILE_LIMIT) files, $(DAILY_QUOTE_LIMIT) quotes per user)."
	@test -n "$(ALARM_EMAIL)" || echo "Note: ALARM_EMAIL is not set in .env, so the alarms will notify no one."
	sam deploy --parameter-overrides 'ClientOrigins=$(CLIENT_ORIGINS)' 'ReservedConcurrency=$(RESERVED_CONCURRENCY)' \
		'GoogleClientId=$(GOOGLE_CLIENT_ID)' 'GoogleClientSecret=$(GOOGLE_CLIENT_SECRET)' 'AuthDomainPrefix=$(AUTH_DOMAIN_PREFIX)' \
		'DailyFileLimit=$(DAILY_FILE_LIMIT)' 'DailyQuoteLimit=$(DAILY_QUOTE_LIMIT)' \
		'AllowedEmails="$(ALLOWED_EMAILS)"' 'WebAppOrigin="$(WEB_APP_ORIGIN)"' 'AlarmEmail="$(ALARM_EMAIL)"' \
		'UnlimitedTenants="$(UNLIMITED_TENANTS)"'

delete:  ## Remove the whole AWS stack
	sam delete

clean:  ## Remove build output and caches
	rm -rf .aws-sam .pytest_cache .mypy_cache .coverage htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
