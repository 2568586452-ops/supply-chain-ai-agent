# Supply-Chain AI Agent — developer Makefile
# `make install` -> `make db-init` -> `make api` -> open http://127.0.0.1:8010/dashboard/index.html

PYTHON ?= python
API_DIR := skill-api
PIP := $(PYTHON) -m pip

.PHONY: install db-init api demo test lint ci help

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

install: ## Install runtime dependencies
	$(PIP) install -r $(API_DIR)/requirements.txt

db-init: ## Create the five ledger tables in MySQL (uses .env credentials)
	$(PYTHON) db/apply_schema.py

api: ## Start the FastAPI service (calc skills + dashboard push + manual reflow)
	cd $(API_DIR) && $(PYTHON) -m uvicorn main:app --host 127.0.0.1 --port 8010

demo: ## Run one optimization round against the local service and print the summary
	$(PYTHON) scripts/run_one_round.py --mock

test: ## Run unit tests (no database required)
	$(PYTHON) -m pytest -q

lint: ## Static checks (ruff)
	$(PYTHON) -m ruff check skill-api tests

ci: lint test ## What GitHub Actions runs on every push
