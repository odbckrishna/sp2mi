# SP to MI conversion. Run `make help`.
PY ?= python3
VENV = .venv
BIN = $(VENV)/bin
ARGS ?=

help:            ## Show targets
	@grep -E '^[a-z-]+:.*##' Makefile | awk -F':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

venv:            ## Create virtual env and install core deps
	$(PY) -m venv $(VENV) && $(BIN)/pip install -q -r requirements.txt

llm:             ## Install optional LangChain/LLM deps
	$(BIN)/pip install -q -r requirements-llm.txt

wheels:          ## Download all wheels for an offline office install
	$(PY) -m pip download -d wheels -r requirements.txt -r requirements-llm.txt

offline-install: ## Install from ./wheels with no internet
	$(PY) -m venv $(VENV) && $(BIN)/pip install --no-index --find-links wheels -r requirements.txt

login:           ## Sign in: Azure (for Azure DevOps) + Databricks CLI profile: make login HOST=https://adb-... PROFILE=dev
	az login
	databricks auth login --host $(HOST) -p $(PROFILE)

ui:              ## Start the self-service UI
	$(BIN)/streamlit run app.py

inventory:       ## CLI inventory + report: make inventory ARGS="--org O --project P --repo R --branch main"
	$(BIN)/python -m sp_to_mi.core inventory $(ARGS)

convert:         ## CLI convert: make convert ARGS="--org O ... --selection inventory.csv"
	$(BIN)/python -m sp_to_mi.core convert $(ARGS)

access:          ## What access you need + check what you have: make access ARGS="--org O --project P --repo R --branch main"
	$(BIN)/python -m sp_to_mi.access $(ARGS)

test:            ## Offline end-to-end test on a sample repo (no Azure needed)
	$(BIN)/python tests/test_e2e.py

APP ?= sp-to-mi
WS_PATH ?= /Workspace/Shared/apps/sp-to-mi
deploy-app:      ## Deploy to Databricks Apps: make deploy-app WS_PATH=/Workspace/...
	databricks sync --exclude-from .gitignore . $(WS_PATH)
	databricks apps deploy $(APP) --source-code-path $(WS_PATH)

clean:           ## Remove working copies and outputs
	rm -rf work payloads inventory.csv inventory_report.md change_log.csv

.PHONY: help venv llm wheels offline-install login ui inventory convert access test deploy-app clean
