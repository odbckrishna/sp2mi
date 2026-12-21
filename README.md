# SP to MI conversion

Moves ADF pipelines, CI/CD pipelines and Databricks workflows from service principals and personal
accounts to **managed identity** and **groups**, on a feature branch, without ever writing a real
identity, email or secret into the repo.

Works fully without an LLM. AI review is an optional add-on (LangChain), switched on by variables.

![Inventory and report](docs/screenshots/03-inventory-report.png)

## Quick start (uv)

Install [uv](https://docs.astral.sh/uv/) once (`pip install uv`, or `winget install astral-sh.uv` on Windows), then:

```bash
make setup                                    # uv sync: creates .venv from uv.lock (Python 3.11)
make demo                                     # explore every page with sample data, no Azure needed
make login HOST=https://adb-xxx.azuredatabricks.net PROFILE=dev   # az login + Databricks CLI profile
make ui                                       # the real thing, at http://localhost:8501
make test                                     # offline end-to-end tests
```

Without make: `uv sync`, `uv run streamlit run app.py`, `uv run sp2mi --help`, `uv run sp2mi-access --help`, `uv run pytest`.

### Optional AI
`make setup EXTRA=anthropic` (or `openai`, `azure`, `ollama`, `databricks`), then set `LLM_PROVIDER`,
`LLM_MODEL`, `LLM_API_KEY` in `.env` (copy `.env.example`). Switching from Claude to Codex/OpenAI is a
variable change, no code change.

### Office with no internet
At home: `make wheels` (downloads every wheel into `./wheels`). Copy the whole folder to the office. There:

```bash
make offline-install          # uv venv + install from ./wheels only
make ui OFFLINE=1             # every target works with OFFLINE=1 (uv run --no-sync)
```

### Dependencies
`pyproject.toml` is the source of truth; `uv.lock` pins exact versions. `make lock` re-resolves and
refreshes `requirements.txt` (used by Databricks Apps and plain pip).

## Pages

| # | Page | What you do |
|---|---|---|
| 0 | **Prerequisites** | Mandatory first step. Pick what you're migrating (Databricks workflows, ADF pipelines, CI/CD pipelines); it checks installation, sign-ins and access live, shows what's missing, and gives an access request to send to your admin. Read-only. |
| 1 | **Inventory & report** | Scan the production branch you pick (main, develop, ...) and the live workspace. Counts, candidates, backups, workspace-only jobs. |
| 2 | **Identities (include / exclude)** | Every service principal app ID and email found, masked. Untick to exclude an identity: it stays unchanged in **every** file. |
| 3 | **Select & convert** | Pick objects, name the feature branch, type the managed identity / groups (hidden), validate and convert. |
| 4 | **AI review** | Optional: prioritise the inventory, review the change log, draft the PR. |

### 0 · Prerequisites
Start here, every developer, every time. Only requirements for the scope you pick are mandatory: for
Databricks-only work the ADF items show as "not needed", and the reverse.

| Status | Meaning |
|---|---|
| ✅ ready | checked live and fine |
| ❌ missing | mandatory and not there - inventory/convert stay locked until fixed (or you tick "continue anyway") |
| ⚠️ confirm | can't be checked without making a change; confirm with your admin and tick it |
| ➖ not needed | outside the scope you picked |

Stages: **setup / inventory / convert** items are mandatory to start; **deploy** items are needed later
and don't block. "Download access request" produces a table of what's missing and who grants it.
CLI: `uv run sp2mi-access --scope dbx,adf,cicd --org O --project P --repo R --branch main --request-out access_request.md`
(exit code 1 when something mandatory is missing).

![Prerequisites](docs/screenshots/01-prerequisites.png)
![Prerequisites checked](docs/screenshots/02-prerequisites-checked.png)

### 1 · Inventory & report
![Inventory and report](docs/screenshots/03-inventory-report.png)

### 2 · Identities (include / exclude)
Service principals that belong to other teams or platforms (or anything you don't own) can be excluded
here. Lists only ever hold a masked value and a one-way hash, never the real ID or email. Save the list
as `identities.csv` and reuse it from the CLI with `--identities identities.csv`.

![Identities](docs/screenshots/04-identities.png)

### 3 · Select & convert
![Select](docs/screenshots/05-select-convert.png)
![Converted](docs/screenshots/06-converted.png)

### 4 · AI review
![AI review](docs/screenshots/07-ai-review.png)

Screenshots come from `make demo` (sample data). Retake them after UI changes.

## Appearance

- **Light or dark**: the app's ⋮ menu → Settings → Theme (System / Light / Dark). Dark is the default.
- **Accent**: sidebar → Appearance → Indigo, Teal, Copper or Graphite (default in `config.yaml` → `ui.accent`).
- Design system lives in `sp_to_mi/ui.py` (colour tokens, header, progress track, cards, badges, tables);
  base colours for both modes are in `.streamlit/config.toml`. No web fonts or external assets are loaded.

![Light theme](docs/screenshots/00-light-theme.png)

## CLI

```bash
uv run sp2mi-access --scope dbx,adf,cicd --org ORG --project PROJ --repo REPO --branch main
uv run sp2mi inventory --org ORG --project PROJ --repo REPO --branch main      # writes inventory.csv, identities.csv, report
# inventory.csv: put Y in 'convert' for objects;  identities.csv: put N in 'convert' to exclude an identity
uv run sp2mi convert --org ORG --project PROJ --repo REPO --branch main \
    --selection inventory.csv --identities identities.csv [--create-variable-group] [--push]
```

## How it connects (managed identity only, no service principal secrets)

Recommended: run everything **locally** from VS Code.

| Connection | How | Set up once |
|---|---|---|
| Azure DevOps (repos, branches, variable groups) | your Entra ID sign-in | `az login` |
| Databricks (jobs, permissions, bundle validate) | **Databricks CLI** profile | `databricks auth login --host https://adb-... -p dev` |
| On a build agent / Azure VM | its managed identity | `SP2MI_AUTH=managed_identity` (+ `SP2MI_MI_CLIENT_ID` for user-assigned) |
| Inside a Databricks job | Unity Catalog service credential (Access Connector managed identity) | `SP2MI_SERVICE_CREDENTIAL=<name>` |

Pick the Databricks profile in the UI sidebar or with `DATABRICKS_CONFIG_PROFILE`. Service principal
secrets (`AZURE_CLIENT_SECRET`) are deliberately ignored.

### Databricks Apps (optional)
`make deploy-app WS_PATH=/Workspace/... PROFILE=dev` deploys the same UI with `app.yaml`. Databricks
API calls use the app's own identity. Databricks Apps can't sign in to Azure DevOps with a managed
identity today, so use the app for the Prerequisites and report pages and run inventory/convert locally.

## What convert does

- takes the current workspace version of each JSON job when a workspace is connected,
- removes read-only fields (job_id, created_time, creator_user_name, run_as_user_name, format),
- sets `run_as.service_principal_name`, swaps people for groups in permissions, old service principal
  IDs for the managed identity and emails for the notification group, always as **variable references**,
  and only for identities you included,
- validates against the Databricks Jobs API 2.2 JobSettings schema, plus `databricks bundle validate`
  when the CLI is available,
- writes ready-to-use `reset` / `create` / `permissions` payloads to `./payloads` (outside the repo),
- converts ADF Databricks linked services from token to MSI, and ADF emails to a global parameter,
- refuses to commit if validation fails or any entered value appears in any file,
- commits on the feature branch; pushes only when asked.

## Where values live

| Thing | In repo | Where the value is |
|---|---|---|
| Managed identity app ID | `${var.mi_application_id}` / `__MI_APPLICATION_ID__` / `$(MI_APPLICATION_ID)` | ADO secret variable `MI_APPLICATION_ID` |
| Notification group email | `${var.notification_group}` / `$(NOTIFICATION_GROUP)` / ADF global parameter | ADO secret variable `NOTIFICATION_GROUP` |
| Databricks access group | `${var.dbx_access_group}` / `__DBX_ACCESS_GROUP__` | ADO secret variable `DBX_ACCESS_GROUP` |
| Excluded identities | hashes + masked values in `identities.csv` (git-ignored) | never stored in clear |
| LLM API key | never | `.env` (git-ignored) |

`pipelines/templates/databricks-deploy-mi.yml` maps the secret variables into the deployment.

## Manual items (flagged, not auto-changed)

Notebooks in personal `/Users/...` folders, Spark OAuth `fs.azure.account.oauth2.*` settings (move to a
Unity Catalog storage credential with an Access Connector), PATs in code, SP client secrets, ADO
service connections (convert to workload identity federation), ADF linked services without
`workspaceResourceId`.

## Not yet done

- Tested offline on sample data only; first real run should be on a non-production project.
- No apply-to-workspace step yet (payloads are prepared; applying via the Databricks CLI is next).
