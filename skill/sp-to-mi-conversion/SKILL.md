---
name: sp-to-mi-conversion
description: Inventory and convert Azure DevOps repos (ADF pipelines, CI/CD pipelines, Databricks workflows) from service principals and personal accounts to managed identity and groups on a feature branch.
---

# SP to MI conversion

Use this when the user wants to find or convert service principal / personal identities, hardcoded
emails or secrets in ADF, Azure DevOps pipelines or Databricks workflows to managed identity and groups.

The tool is `scripts/core.py` (same as `sp_to_mi/core.py` in the project). It needs `azure-identity`,
`requests` and `PyYAML`, and an Entra ID sign-in (`az login` or a managed identity).

## Steps

0. Runs locally: Azure DevOps via `az login`, Databricks via the Databricks CLI profile (`DATABRICKS_CONFIG_PROFILE`). Check access first with `python -m sp_to_mi.access --org O --project P --repo R --branch B`. Managed identity / user sign-in only, never service principal secrets.
1. **Ask** for organisation, project, repo and the production branch for this project (main, develop...).
   Ask for the Databricks workspace URL if they want live comparison. Do not ask for identities yet.
2. **Inventory first, always.** Run
   `python scripts/core.py inventory --org O --project P --repo R --branch B [--databricks-host URL]`.
   Show the user the report: total objects, MI candidates, SP/person -> MI count, hardcoded emails,
   manual items, backup/unused, workspace-only. Recommend converting active candidates and reviewing
   backup/unused/workspace-only ones for decommission.
3. **Identities.** Show identities.csv (masked). Ask which service principals / emails to exclude (other teams, shared platform SPs); set convert=N for those. Pass `--identities identities.csv` to convert.
4. **Let the user choose** which objects to convert (row numbers or IDs). Never convert everything by default.
4. **Convert.** The user types the managed identity application ID, notification group and access
   group themselves at the hidden prompts, or sets them as environment variables in their own shell.
   Never ask them to paste these into the chat, and never echo them.
   `python scripts/core.py convert --org O --project P --repo R --branch B --select 1,3 --feature-branch NAME [--databricks-host URL]`
5. If validation fails, show the errors and fix the cause; do not bypass validation or the secret guard.
6. Only add `--push` or `--create-variable-group` when the user explicitly asks for that step.
7. Finish with: feature branch name, change log summary, manual items left, and the PR to raise.

## Rules
- No real IDs, emails or secrets in repo files, payloads, logs or messages; variable references only.
- Changes only on a feature branch from the chosen production branch.
- Do not rewrite `/Users/<email>/` notebook paths; flag them.
- Databricks jobs must pass the Jobs API 2.2 checks before commit.
