# SP to MI conversion

Moves ADF pipelines, CI/CD pipelines and Databricks workflows from service principals and personal
accounts to **managed identity** and **groups**, on a feature branch, without ever writing a real
identity, email or secret into the repo.

Works fully offline from any LLM. AI review is an optional add-on (LangChain), switched on by variables.

## Quick start

```bash
make venv          # or: make wheels (at home) -> copy folder -> make offline-install (office)
az login           # Entra ID sign-in, same as ADF; no PATs
make ui            # self-service UI at http://localhost:8501
make test          # offline end-to-end test, no Azure needed
```

CLI instead of UI:

```bash
make inventory ARGS="--org ORG --project PROJ --repo REPO --branch main [--databricks-host https://adb-...]"
# put Y in the 'convert' column of inventory.csv, then
make convert ARGS="--org ORG --project PROJ --repo REPO --branch main --selection inventory.csv [--databricks-host ...] [--create-variable-group] [--push]"
```

## How it connects (managed identity only, no service principal secrets)

Recommended: run everything **locally** from VS Code.

| Connection | How | Set up once |
|---|---|---|
| Azure DevOps (repos, branches, variable groups) | your Entra ID sign-in | `az login` |
| Databricks (jobs, permissions, bundle validate) | **Databricks CLI** profile | `databricks auth login --host https://adb-... -p dev` |
| On a build agent / Azure VM | its managed identity | `SP2MI_AUTH=managed_identity` (+ `SP2MI_MI_CLIENT_ID` for user-assigned) |
| Inside a Databricks job | Unity Catalog service credential (Access Connector managed identity) | `SP2MI_SERVICE_CREDENTIAL=<name>` |

`make login HOST=https://adb-... PROFILE=dev` does both sign-ins. Pick the profile in the UI sidebar or
with `DATABRICKS_CONFIG_PROFILE`. Service principal secrets (`AZURE_CLIENT_SECRET`) are deliberately ignored.

The **Access** tab (or `make access ARGS=...`) lists every permission you need in Azure DevOps,
Databricks and Azure, who grants it, and checks live what you already have.

### Databricks Apps (optional)
`make deploy-app` deploys the same UI with `app.yaml`. Databricks API calls use the app's own identity.
Databricks Apps can't sign in to Azure DevOps with a managed identity today, so use the app for the
Access and report pages and run inventory/convert locally.

## Flow

1. **Inventory & report** - clones the production branch you choose (main, develop, ...) and lists
   every object: Databricks workflows (bundle YAML and JSON), ADF pipelines that call Databricks, ADF
   Databricks linked services, CI/CD pipelines. With a workspace URL it also lists jobs that exist only
   in Databricks (backup / decommission candidates) and each job's last run. The report shows how many
   objects there are, how many can move from SP / person to managed identity, how many have hardcoded
   emails, how many need manual work and how many look like backups or unused.
2. **Select & convert** - you pick objects. You enter the feature branch name, the managed identity
   application ID, the notification group email and the Databricks access group (hidden). Then it:
   - takes the current workspace version of each JSON job when a workspace URL is given,
   - removes read-only fields (job_id, created_time, creator_user_name, run_as_user_name, format),
   - sets `run_as.service_principal_name`, swaps people for groups in permissions and emails for the
     notification group, always as **variable references**,
   - validates against the Databricks Jobs API 2.2 JobSettings schema (unknown fields, task keys and
     dependencies, run_as, email_notifications, schedule/trigger rules, ACL entries),
   - writes ready-to-use `reset` / `create` / `permissions` payloads to `./payloads` (outside the repo),
   - converts ADF Databricks linked services from token to MSI, and ADF emails to a global parameter,
   - refuses to commit if validation fails or any entered value appears in any file,
   - commits on the feature branch; pushes only when asked.
3. **AI review** (optional) - prioritises the inventory, reviews the change log, drafts the PR text.

## Where values live

| Thing | In repo | Where the value is |
|---|---|---|
| Managed identity app ID | `${var.mi_application_id}` / `__MI_APPLICATION_ID__` | ADO secret variable `MI_APPLICATION_ID` |
| Notification group email | `${var.notification_group}` / `$(NOTIFICATION_GROUP)` / ADF global parameter | ADO secret variable `NOTIFICATION_GROUP` |
| Databricks access group | `${var.dbx_access_group}` / `__DBX_ACCESS_GROUP__` | ADO secret variable `DBX_ACCESS_GROUP` |
| LLM API key | never | `.env` (git-ignored) |

`pipelines/templates/databricks-deploy-mi.yml` maps the secret variables into the deployment.

## Switching AI provider (no code change)

Set in `.env`: `LLM_PROVIDER` = `none` | `anthropic` | `openai` | `azure_openai` | `ollama`,
plus `LLM_MODEL`, `LLM_API_KEY`, `LLM_ENDPOINT`. Then `make llm`.

## Manual items (flagged, not auto-changed)

Notebooks in personal `/Users/...` folders, Spark OAuth `fs.azure.account.oauth2.*` settings (move to a
Unity Catalog storage credential with an Access Connector), PATs in code, SP client secrets, ADO
service connections (convert to workload identity federation), ADF linked services without
`workspaceResourceId`.

## Not yet done

- Tested offline on a sample repo only; first real run should be on a non-production project.
- No apply-to-workspace step yet (payloads are prepared; calling the API is a planned next step).
- UI styles are generic (azure, databricks, slate, neutral); match your DDF scan look by editing `THEMES` in `app.py`.
