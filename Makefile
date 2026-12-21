# SP to MI conversion. Uses uv (https://docs.astral.sh/uv/). Run `make help`.
ARGS ?=
APP ?= sp-to-mi
WS_PATH ?= /Workspace/Shared/apps/sp-to-mi
HOST ?=
PROFILE ?= DEFAULT
EXTRA ?=
OFFLINE ?=
RUN = uv run $(if $(OFFLINE),--no-sync,)

help:            ## Show targets
	@grep -E '^[a-z-]+:.*##' Makefile | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

setup:           ## Create .venv and install everything from uv.lock (add EXTRA=anthropic etc. for AI)
	uv sync $(if $(EXTRA),--extra $(EXTRA),)

lock:            ## Re-resolve dependencies and refresh requirements.txt (for Databricks Apps / pip users)
	uv lock
	uv export --no-hashes --no-dev --no-emit-project -o requirements.txt

wheels:          ## At home: download all wheels for an offline office install
	uv export --no-hashes --no-dev --no-emit-project -o requirements.txt
	uv run --with pip python -m pip download -d wheels -r requirements.txt hatchling editables pytest

offline-install: ## In the office: install from ./wheels, no internet. Then use OFFLINE=1, e.g. make ui OFFLINE=1
	uv venv --clear
	uv pip install --no-index --find-links wheels -r requirements.txt pytest
	uv pip install --no-index --find-links wheels --no-deps -e .

login:           ## Sign in: make login HOST=https://adb-... PROFILE=dev
	az login
	databricks auth login --host $(HOST) -p $(PROFILE)

ui:              ## Start the self-service UI
	$(RUN) streamlit run app.py

demo:            ## Explore the UI with sample data, no Azure needed
	SP2MI_DEMO=1 $(RUN) streamlit run app.py

access:          ## Access needed + live check: make access ARGS="--org O --project P --repo R --branch main"
	$(RUN) sp2mi-access $(ARGS)

inventory:       ## CLI inventory: make inventory ARGS="--org O --project P --repo R --branch main"
	$(RUN) sp2mi inventory $(ARGS)

convert:         ## CLI convert: make convert ARGS="... --selection inventory.csv --identities identities.csv"
	$(RUN) sp2mi convert $(ARGS)

test:            ## Offline end-to-end tests (no Azure needed)
	$(RUN) pytest -q

deploy-app:      ## Deploy the UI to Databricks Apps: make deploy-app WS_PATH=/Workspace/... PROFILE=dev
	uv export --no-hashes --no-dev --no-emit-project -o requirements.txt
	databricks sync --exclude-from .gitignore . $(WS_PATH) -p $(PROFILE)
	databricks apps deploy $(APP) --source-code-path $(WS_PATH) -p $(PROFILE)

clean:           ## Remove working copies and outputs
	rm -rf work payloads inventory.csv inventory_report.md identities.csv change_log.csv

.PHONY: help setup lock wheels offline-install login ui demo access inventory convert test deploy-app clean
