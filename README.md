# SP to MI conversion

Moves ADF pipelines, CI/CD pipelines and Databricks workflows from service principals and personal
accounts to **managed identity** and **groups**, on a feature branch, without ever writing a real
identity, email or secret into the repo.

Works fully without an LLM. AI is an optional add-on (LangChain), switched on by variables. The AI never
writes code: every conversion is done by deterministic tools that the AI agent can only call.

The UI is a guided flow: pick the repo and production branch, read the executive summary, compare current
vs new, check in on a feature branch, run the repo's CI/CD pipelines and open the pull request. A
Management page shows, per repo, how many impacted objects are completed and how much is still pending.

## Quick start (uv)

Install [uv](https://docs.astral.sh/uv/) once (`pip install uv`, or `winget install astral-sh.uv` on Windows), then:

```bash
uv sync                      # creates .venv from uv.lock (Python 3.11)
uv run sp2mi-demo            # explore every page with sample data, no Azure needed
az login                     # Azure DevOps sign-in
databricks auth login --host https://adb-xxx.azuredatabricks.net -p dev   # Databricks CLI profile
uv run sp2mi-ui              # the real thing, at http://localhost:8501
uv run pytest                # offline end-to-end tests
```

No Makefile: every command is plain `uv` and works the same in PowerShell, cmd and bash.
`uv run` keeps `.venv` in step with `uv.lock` before each command, so `uv sync` is only needed once.

`uv run sp2mi` lists every command. `uv run sp2mi demo`, `ui`, `access` and `agent` are the same as the
`sp2mi-demo`, `sp2mi-ui`, `sp2mi-access` and `sp2mi-agent` commands below.

| Task | Command |
|---|---|
| Install / update | `uv sync` (with AI: `uv sync --extra anthropic`) |
| UI | `uv run sp2mi-ui` (extra args go to Streamlit, e.g. `--server.port 8502`) |
| UI with sample data | `uv run sp2mi-demo` |
| Prerequisites check | `uv run sp2mi-access --scope dbx,adf,cicd --org O --project P --repo R --branch main` |
| Inventory | `uv run sp2mi inventory --org O --project P --repo R --branch main` |
| Convert | `uv run sp2mi convert ... --selection inventory.csv --identities identities.csv` |
| Convert with the AI agent | `uv run sp2mi-agent --org O --project P --repo R --branch main --selection inventory.csv` |
| Tests | `uv run pytest` (agent test too: `uv run --with langchain-core python -m pytest`) |
| Change dependencies | `uv add <pkg>` / `uv remove <pkg>`, then refresh `requirements.txt` (see Dependencies) |

### Optional AI
`uv sync --extra anthropic` (or `openai`, `azure`, `ollama`, `databricks`), then set `LLM_PROVIDER`,
`LLM_MODEL`, `LLM_API_KEY` in `.env` (copy `.env.example`). Switching from Claude to Codex/OpenAI is a
variable change, no code change. Real environment variables win over `.env`.

**Local model with Ollama** (no API key, nothing leaves the machine):

```bash
ollama pull gemma3:4b             # once (~3.3 GB); Ollama from https://ollama.com
uv sync --extra ollama            # once; a plain `uv sync` later removes the extra again
```

`.env`:

```
LLM_PROVIDER=ollama
LLM_MODEL=gemma3:4b
```

`LLM_NUM_CTX` sets the context window (default 16384; Ollama's own default is too small for the reviews and
the agent). gemma3 has no native tool calling, so the agent switches to JSON replies by itself
(`LLM_TOOL_MODE=auto`); the same tools and rules apply. A 4B model is fine for the summary and PR draft but
may need more steps or stop early as an agent; the deterministic **Check in** button doesn't need AI at all.

### AI agent: conversions only through tools
The model doesn't write or edit code. It drives the conversion tools in `sp_to_mi/tools.py`, which call the
same converters as `sp2mi convert`, so a conversion gives the same result with or without AI.

| Tool | What it does |
|---|---|
| `scan_repo`, `list_objects`, `list_identities`, `show_object` | read the production branch (masked) |
| `preview_conversion`, `show_changes` | dry-run diff of one object / diff of the feature branch so far |
| `convert_databricks_bundle_job` | bundle YAML: run_as, permissions, SP IDs, emails → `${var.*}` |
| `convert_databricks_job_json` | job JSON: live version, read-only fields dropped, `__TOKENS__`, payloads |
| `export_and_convert_workspace_job` | workspace-only job → `databricks/jobs/<name>.json`, then as above |
| `convert_cicd_pipeline` | pipeline YAML: SP client IDs / emails → `$(VARIABLES)` |
| `convert_adf_pipeline`, `convert_adf_linked_service` | emails → global parameter; token → MSI |
| `exclude_identities` | exclude more identities (before converting; never re-includes) |
| `manual_guidance` | fixed, reviewed steps for MANUAL findings (no AI-written fixes) |
| `validate_changes` | deploy files, Jobs API 2.2 validation, `bundle validate`, compliance guard |
| `commit_changes` | commit on the feature branch, only if allowed and every check passes |

The rules are enforced inside the tools, not by the prompt:

- the agent can convert only objects you selected;
- it sees masked data only, and no tool takes or returns identity values;
- it commits only when you allow it (`--commit`, or the toggle in the UI);
- it never pushes or creates the variable group.

```bash
uv sync --extra anthropic                                  # once, any AI extra
uv run sp2mi-agent --list-tools                            # no AI needed
uv run sp2mi-agent --org O --project P --repo R --branch main --selection inventory.csv \
    --identities identities.csv [--commit] [--push] "Convert the selected objects and validate them"
```

In the UI (with AI on): Migration → step 4 **Check in** → *Or let the AI agent do the conversion*.

### Office with no internet
At home, download every wheel into `./wheels`:

```bash
uv export --no-hashes --no-dev --no-emit-project -o requirements.txt
uv run --with pip python -m pip download -d wheels -r requirements.txt hatchling editables pytest
```

Copy the whole folder to the office, delete any copied `.venv`, then:

```bash
uv venv
uv pip install --no-index --find-links wheels -r requirements.txt pytest
uv pip install --no-index --find-links wheels --no-deps -e .
```

Then tell `uv run` not to sync or go online, once per shell, and use the same commands as above:

```bash
export UV_NO_SYNC=1 UV_OFFLINE=1                   # bash
$env:UV_NO_SYNC = "1"; $env:UV_OFFLINE = "1"       # PowerShell
uv run sp2mi-ui
```

### Dependencies
`pyproject.toml` is the source of truth; `uv.lock` pins exact versions. After changing dependencies,
re-lock and refresh `requirements.txt` (used by Databricks Apps and plain pip):

```bash
uv lock
uv export --no-hashes --no-dev --no-emit-project -o requirements.txt
```

`uv.lock` is written by uv 0.10; an older uv rewrites the whole file, so re-lock with `uvx uv@0.10.0 lock` if
yours is older (`uv --version`). `[tool.uv] constraint-dependencies` keeps pyarrow below 26 on Python < 3.12:
the `databricks` AI extra holds NumPy at 1.x there, and pyarrow 26 needs NumPy 2 (every table in the UI
would fail).

### Troubleshooting
- `error: failed to remove file ...\.venv\Scripts\sp2mi-....exe: ... used by another process`: the UI (or
  another sp2mi command) is still running while `uv run` reinstalls the project after a `pyproject.toml` change.
  Windows can't replace a running `.exe`. Stop it (Ctrl+C in its terminal), then run `uv sync` once.
  To keep it running, use `uv run --no-sync ...` meanwhile.

### Clean up
Outputs are git-ignored: `work/`, `payloads/`, `inventory.csv`, `inventory_report.md`, `identities.csv`,
`change_log.csv`, `access_request.md`. Delete them by hand when you're done.

## Pages

Two pages, at the top: **Migration** (a five-step guided flow) and **Management** (progress across repos).

### Migration

| Step | What you do |
|---|---|
| 1 · Home | Pick the repository, its production branch (main, develop, ...) and what you're migrating (Databricks workflows, ADF pipelines, CI/CD pipelines). **Submit** checks your access, then scans that branch and the live workspace. Read-only. |
| 2 · Executive summary | What's in scope and what will change: objects per area, service principal / person → managed identity, emails → notification group, people → access group, manual items, backups. Prerequisites panel, download as Markdown, optional AI view. |
| 3 · Current vs new | Tick the objects to convert (pending and active ones are ticked), untick identities to exclude (masked), and type the managed identity app ID, notification group and access group (hidden). **Show current vs new** lists every setting that changes, current → new, with the typed value masked. |
| 4 · Check in | Cuts `feature/...` from the production branch, converts only the ticked objects, validates (Jobs API 2.2, `bundle validate`), checks that no typed value is in any file, commits and pushes. Stores the values in a secret ADO variable group (optional), then drops them from memory. |
| 5 · CI / CD | Lists the repo's existing Azure DevOps pipelines. Run them on the feature branch (that deploys to **dev**) and watch the stages; runs triggered by the push show up too. Then create the pull request into the production branch: merging it runs the **production** deployment. |

Guard rails, whatever you click: pipelines only run on, and pull requests only open from, `feature/`
branches; nothing is ever pushed to or run on the production branch. Identity values never reach the repo,
the payloads, the PR text or a model.

**Prerequisites** are checked live when you press Submit. Only the scope you picked is mandatory (for
Databricks-only work the ADF items show as "not needed"). The panel is on the summary and check-in steps;
a missing mandatory item blocks the check-in until it's fixed or you tick "Continue anyway".

| Status | Meaning |
|---|---|
| ✅ ready | checked live and fine |
| ❌ missing | mandatory and not there - check-in stays locked until fixed (or you tick "continue anyway") |
| ⚠️ confirm | can't be checked without making a change; confirm with your admin and tick it |
| ➖ not needed | outside the scope you picked |

Stages: **setup / inventory / convert** items are mandatory to start; **deploy** items are needed later
and don't block. "Download access request" produces a table of what's missing and who grants it.
CLI: `uv run sp2mi-access --scope dbx,adf,cicd --org O --project P --repo R --branch main --request-out access_request.md`
(exit code 1 when something mandatory is missing).

Excluded identities (step 3) are saved as `identities.csv` (masked value + one-way hash only), which the
Management page and the CLI (`--identities identities.csv`) reuse.

### Management

Pick one or more repositories and the production branch, then **Refresh status**. Each repo is cloned
read-only and every object that's in scope for SP to MI is listed with its status:

| Status | Meaning |
|---|---|
| Completed | converted on the production branch: variable references in place, nothing left for the converter |
| In review | still pending on the production branch, but converted on an open pull request from a `feature/` branch |
| Pending | the converter would still change it (service principal, person or email left) |
| Manual | only manual work left (personal `/Users` folder, SP secret, PAT, Spark OAuth, ...) |

The percentages (completed / pending) are over impacted objects only: objects that never had an identity,
and the deploy template the tool adds, aren't counted. Identity exclusions from `identities.csv` are
respected (toggle), so an excluded identity doesn't count as pending. Up to 10 open pull requests per repo
are checked. "Download status (.csv)" exports the list.

Screenshots in `docs/screenshots` are from the earlier tabbed UI and need retaking with `uv run sp2mi-demo`.

## Appearance

- **Light or dark**: the app's ⋮ menu → Settings → Theme (System / Light / Dark). Dark is the default.
- **Accent**: sidebar → Appearance → Indigo, Teal, Copper or Graphite (default in `config.yaml` → `ui.accent`).
- Design system lives in `sp_to_mi/ui.py` (colour tokens, header, progress track, cards, badges, tables);
  base colours for both modes are in `.streamlit/config.toml`. No web fonts or external assets are loaded.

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
Deploys the same UI with `app.yaml`:

```bash
uv export --no-hashes --no-dev --no-emit-project -o requirements.txt
databricks sync --exclude-from .gitignore . /Workspace/Shared/apps/sp-to-mi -p dev
databricks apps deploy sp-to-mi --source-code-path /Workspace/Shared/apps/sp-to-mi -p dev
```

Databricks API calls use the app's own identity. Databricks Apps can't sign in to Azure DevOps with a managed
identity today, and both pages need Azure DevOps, so run the Migration and Management pages locally.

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

- Tested offline on sample data only; first real run should be on a non-production project. The CI/CD step
  and the Management page's pull request check have only run against the demo's simulated Azure DevOps.
- No apply-to-workspace step yet (payloads are prepared; applying via the Databricks CLI is next).
