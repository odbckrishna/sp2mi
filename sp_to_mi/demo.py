"""
Demo mode: explore the whole UI with a built-in sample repo and sample workspace, no Azure needed.
Run:  make demo   (SP2MI_DEMO=1 streamlit run app.py)
Nothing leaves your machine; the "Azure DevOps repo" is a local git repo in a temp folder.
"""
import json, os, subprocess, tempfile
from pathlib import Path

SAMPLE = {
    "databricks.yml": "bundle:\n  name: demo\ninclude:\n  - resources/*.yml\n",
    "resources/jobs.yml": """resources:
  jobs:
    etl:
      name: sales_etl
      run_as:
        user_name: john.smith@contoso.com
      email_notifications:
        on_failure:
          - john.smith@contoso.com
      schedule:
        quartz_cron_expression: "0 0 2 * * ?"
        timezone_id: UTC
      permissions:
        - user_name: jane.doe@contoso.com
          level: CAN_MANAGE
      tasks:
        - task_key: t1
          notebook_task:
            notebook_path: /Users/john.smith@contoso.com/etl
    etl_backup:
      name: sales_etl_backup
      run_as:
        user_name: john.smith@contoso.com
      tasks:
        - task_key: t1
          notebook_task:
            notebook_path: /Shared/etl
""",
    "databricks/jobs/finance.json": json.dumps({
        "job_id": 123, "created_time": 1, "creator_user_name": "a.b@contoso.com",
        "settings": {"name": "finance_daily", "format": "MULTI_TASK",
                     "email_notifications": {"on_failure": ["a.b@contoso.com"]},
                     "tasks": [{"task_key": "a", "notebook_task": {"notebook_path": "/Shared/x"}}],
                     "access_control_list": [{"user_name": "a.b@contoso.com", "permission_level": "IS_OWNER"},
                                             {"service_principal_name": "7c2e4a10-5b3d-4e8f-9a61-2d4c8b9e0f13",
                                              "permission_level": "CAN_MANAGE_RUN"}]}}),
    "pipeline/pl_sales.json": json.dumps({"name": "pl_sales", "properties": {"activities": [
        {"name": "nb", "type": "DatabricksNotebook", "linkedServiceName": {"referenceName": "ls_dbx"}},
        {"name": "mail", "type": "WebActivity", "typeProperties": {"body": {"to": "ops@contoso.com"}}}]}}),
    "linkedService/ls_dbx.json": json.dumps({"name": "ls_dbx", "properties": {"type": "AzureDatabricks",
        "typeProperties": {"domain": "https://adb-1.azuredatabricks.net", "accessToken": {"type": "AzureKeyVaultSecret"},
                           "workspaceResourceId": "/subscriptions/x/rg/w"}}}),
    "factory/adf.json": json.dumps({"name": "adf", "type": "Microsoft.DataFactory/factories", "properties": {"globalParameters": {}}}),
    "azure-pipelines.yml": ("trigger: none\nvariables:\n  ARM_CLIENT_ID: 3f8a2b61-0c4d-4e7f-8a95-6b1d2c3e4f50\n"
                            "  PLATFORM_CLIENT_ID: 0d9e8f7a-6b5c-4d3e-2f1a-0b9c8d7e6f5a  # shared platform SP, not ours\n"
                            "steps:\n  - script: echo notify ops.person@contoso.com\n"),
}

# Sample workspace: jobs as the Databricks API would return them
WORKSPACE = {
    "jobs": [
        {"job_id": 101, "settings": {"name": "sales_etl", "schedule": {"pause_status": "UNPAUSED"}},
         "run_as_user_name": "john.smith@contoso.com"},
        {"job_id": 123, "settings": {"name": "finance_daily"}, "run_as_user_name": "a.b@contoso.com"},
        {"job_id": 205, "settings": {"name": "marketing_load_old", "schedule": {"pause_status": "PAUSED"}},
         "run_as_user_name": "old.user@contoso.com"},
        {"job_id": 311, "settings": {"name": "adhoc_copy_of_sales"}, "run_as_user_name": "jane.doe@contoso.com"},
    ],
    "last_run": {101: 1766200000000, 123: 1766100000000, 205: 1730000000000},
}


def enable():
    """Patch core so clone/sign-in/Databricks calls use local sample data."""
    from sp_to_mi import access, core
    base = Path(tempfile.gettempdir(), "sp2mi-demo")
    origin = base / "origin.git"
    env = {**os.environ, "GIT_AUTHOR_NAME": "demo", "GIT_AUTHOR_EMAIL": "demo@example.com",
           "GIT_COMMITTER_NAME": "demo", "GIT_COMMITTER_EMAIL": "demo@example.com"}
    os.environ.update({k: v for k, v in env.items() if k.startswith("GIT_")})
    if not origin.exists():
        seed = base / "seed"
        run = lambda *a, cwd=None: subprocess.run(a, cwd=cwd, check=True, capture_output=True, env=env)  # noqa: E731
        base.mkdir(parents=True, exist_ok=True)
        run("git", "init", "-q", "--bare", str(origin))
        run("git", "init", "-q", "-b", "main", str(seed))
        for f, c in SAMPLE.items():
            Path(seed, f).parent.mkdir(parents=True, exist_ok=True)
            Path(seed, f).write_text(c)
        run("git", "add", ".", cwd=seed)
        run("git", "commit", "-qm", "sample", cwd=seed)
        run("git", "push", "-q", str(origin), "main", cwd=seed)

    core.token = lambda r: "demo"
    core.repo_mode = lambda: "git"
    core.clone = lambda o, p, r, b, d: subprocess.run(
        ["git", "clone", "-q", "--branch", b, str(origin), d], check=True, capture_output=True)
    core.dbx_mode = lambda: "cli"
    core.default_dbx_host = lambda: "https://adb-demo.azuredatabricks.net"

    def dbx_get(host, path, params=None, check=True):
        params = params or {}
        if path == "/api/2.2/jobs/list":
            return {"jobs": WORKSPACE["jobs"], "has_more": False}
        if path == "/api/2.2/jobs/runs/list":
            t = WORKSPACE["last_run"].get(int(params["job_id"]))
            return {"runs": [{"start_time": t}]} if t else {}
        if path == "/api/2.2/jobs/get":
            j = next(x for x in WORKSPACE["jobs"] if x["job_id"] == int(params["job_id"]))
            return {"job_id": j["job_id"], "creator_user_name": j["run_as_user_name"],
                    "settings": {"name": j["settings"]["name"],
                                 "email_notifications": {"on_failure": [j["run_as_user_name"]]},
                                 "tasks": [{"task_key": "main", "notebook_task": {"notebook_path": "/Shared/demo"}}]}}
        if path.startswith("/api/2.0/permissions/jobs/"):
            return {"access_control_list": []}
        return {}
    core.dbx_get = dbx_get

    def check(org="", project="", repo="", branch="", mi_app_id=None):
        return [("Azure CLI signed in", True, "signed in (demo)"),
                ("Azure DevOps token (Entra ID)", True, "token obtained (demo)"),
                ("Repository readable", True, repo or "demo-repo"),
                (f"Branch '{branch or 'main'}' exists", True, ""),
                ("Create branch / push rights", None, "not checked without writing; confirm Contribute + Create branch"),
                ("Databricks CLI installed", True, "Databricks CLI v0.240.0 (demo)"),
                ("Databricks profile 'demo' signed in", True, "workspace https://adb-demo.azuredatabricks.net"),
                ("Workspace admin", False, "you only see jobs shared with you"),
                ("Can list jobs", True, ""),
                ("Managed identity added to workspace", True if mi_app_id else None,
                 "found" if mi_app_id else "enter the MI application ID to check"),
                ("Bundle validate available", True, ""),
                ("'Service principal: User' role on the MI", None, "confirm with your workspace admin")]
    access.check = check
