# Project notes for AI coding assistants (Claude Code, Codex, Copilot)

Read README.md first. This file is the handover from the design conversation.

## What this is
SP to MI conversion: converts ADF pipelines, CI/CD pipelines and Databricks workflows in an Azure
DevOps repo from service principals / personal accounts to managed identity and groups.

## Hard rules (compliance)
- Never write a real managed identity ID, group email, user email or secret into any repo file,
  payload, log or prompt. Use variable references only. The commit guard in `cmd_convert` enforces this; keep it.
- Sign-in: managed identity or the user's own Entra ID login (`core.credential()`). No PATs, no SP secrets.
- Respect the identity include/exclude list (`ALLOWED`, `identities.csv`): excluded identities stay unchanged everywhere. Store only hashes + masked values.
  In the UI/tools, apply a filter with `core.identity_filter(keys)` (per call, per thread), never by setting `core.ALLOWED`.
- Changes go only on a feature branch created from the chosen production branch; never push to main/develop.
  Pipelines are only run on, and PRs only opened from, `feature/` branches (`ado._feature_only`); prod deploys after the PR is merged.
- Convert only objects the user selected. Backup / decommissioned objects are reported, not changed.
- Validate Databricks jobs against the Jobs API 2.2 schema before commit; abort on any error.
- The core must keep working with no LLM (office has no LLM access). AI is optional via `sp_to_mi/llm.py`.

## Layout
- `sp_to_mi/core.py` - discovery, report, conversion, Jobs API validation, payloads, git, ADO variable group. CLI entry.
- `sp_to_mi/tools.py` - conversion tools (ConversionSession methods) and their LangChain wrappers; `sp2mi-agent` CLI.
- `sp_to_mi/llm.py` - LangChain provider switch (env vars, or LLM_* keys from `.env`), review prompts and `run_agent`
  (native tool calling, or JSON replies for models without it, e.g. gemma3 on Ollama). Only masked data goes in.
  Tested locally with Ollama `gemma3:4b` (`uv sync --extra ollama`, `.env`); `LLM_NUM_CTX` defaults to 16384.
- `sp_to_mi/ado.py` - Azure DevOps REST (repos, branches, the repo's existing pipelines, runs + stages, PRs) with the Entra token.
- `sp_to_mi/tracking.py` - Management page status per object (Completed / In review / Pending / Manual) and % pending. Read-only.
- `app.py` - Streamlit shell (sidebar settings in `st.session_state.ctx`, `st.navigation` at the top). Pages in `views/`:
  `migration.py` (5-step wizard: Home, Executive summary, Current vs new, Check in, CI / CD) and `management.py`.
  `sp_to_mi/app_common.py` - helpers shared by the pages. `sp_to_mi/ui.py` - design system (tokens, components).
  `.streamlit/config.toml` - light/dark base.
- `sp_to_mi/demo.py` - sample repo/workspace and a simulated Azure DevOps (`ado_call`) for `uv run sp2mi-demo` and the tests;
  screenshots in docs/screenshots come from it (currently from the old tabbed UI; retake).
- `sp_to_mi/launch.py` - `sp2mi-ui` / `sp2mi-demo` entry points (start Streamlit on app.py, cross-platform).
- `tests/` - offline tests. Run `uv run pytest` after every change. The agent test needs langchain-core
  (not in the default env, to keep uv.lock unchanged): `uv run --with langchain-core python -m pytest`.
  `tests/test_flow.py` drives the whole wizard headless (Streamlit AppTest, demo mode) - keep its widget keys in step.
- `skill/sp-to-mi-conversion/scripts/core.py` must stay identical to `sp_to_mi/core.py` (copy it after changes).
- Tooling: uv only (`pyproject.toml`, `uv.lock`), no Makefile; commands are `uv run <script>` from `[project.scripts]`.
  After changing dependencies: `uv lock` then `uv export --no-hashes --no-dev --no-emit-project -o requirements.txt`.
  The lock is from uv 0.10 (older uv: `uvx uv@0.10.0 lock`). Keep the `pyarrow<26` constraint for Python < 3.12
  (databricks-connect pins NumPy 1.x; pyarrow 26 needs NumPy 2 and breaks every UI table).

## How it connects
- Managed identity / user sign-in only. Never add service principal secret support (EnvironmentCredential is excluded on purpose).
- Local (primary): Azure DevOps via `az login`; Databricks via the Databricks CLI (`dbx_cli`, `dbx_get` use
  `databricks api get` with the chosen profile). `SP2MI_DBX_MODE=cli|rest`, `SP2MI_REPO_MODE=git|rest`.
- Build agent/VM: `SP2MI_AUTH=managed_identity`. Databricks job: `SP2MI_AUTH=service_credential` + UC service credential.
- Databricks Apps: no MI path from Apps to Azure DevOps yet, and both pages need it, so the UI is run locally.
- `sp_to_mi/access.py`: prerequisites (REQUIREMENTS with scope + stage), read-only live checks, readiness gate used by the UI, access request export.

## Planned next steps
1. Apply step via Databricks CLI (`databricks jobs reset --json @payloads/x.reset.json`, `databricks permissions set jobs ...`): call `/api/2.2/jobs/reset` and `/api/2.0/permissions/jobs/{id}` from `./payloads`
   with variable tokens resolved from the ADO variable group (dry-run first).
2. Keep refining the UI in `sp_to_mi/ui.py`. Wizard state lives in `st.session_state` (`step`, `scan`, `compare`,
   `checkin`, `pr`); don't call `st.rerun(scope="app")` from a fragment (it swallows clicks made in that rerun).
3. Auto-fix for Spark OAuth configs -> Unity Catalog external locations.
4. Run `databricks bundle validate` in CI on the feature branch.

## Decisions taken
- AI never writes or edits code. All conversions go through the deterministic converters in `core.CONVERTERS`
  (used by `cmd_convert`) exposed as tools in `tools.py`; the agent only picks tools and explains. Keep the
  rules inside the tools, not the prompt: selection gate, exclusion only narrows, results redacted, no identity
  values in or out, commit only if allowed + validation + leak guard, no push / variable group.
  Manual findings get fixed text from `core.MANUAL_PLAYBOOK` (`manual_guidance` tool), never model-written fixes.
- Bundle YAML: `${var.x}` refs + variables declared in databricks.yml (no defaults).
- Standalone job JSON: `__TOKEN__` placeholders, substituted on the build agent at deploy time.
- ADF: emails -> global parameter `notification_group` (value set by ARM override); linked service -> `authentication: MSI`.
- Personal `/Users/<email>/` notebook paths are never rewritten (would break jobs); flagged MANUAL.
- A job's owner (IS_OWNER) person becomes the managed identity; other people become the access group.
- UI is a wizard (replaced the tabs). CI/CD uses the repo's existing Azure DevOps pipelines: dev deploys on the
  feature branch, prod after the PR into the production branch is merged. The tool never runs anything on prod.
- Status: Pending (converter would still change it) > Manual (only blocking manual work) > Completed (MI markers)
  > Not impacted; "In review" = converted on an open PR from a feature/ branch. The tool's own deploy template
  (`core.DEPLOY_TEMPLATE`) is Not impacted, so it never counts as progress.
