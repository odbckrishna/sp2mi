"""
Demo mode: explore the whole UI with a built-in sample repo and sample workspace, no Azure needed.
Run:  uv run sp2mi-demo   (same as SP2MI_DEMO=1 streamlit run app.py)
Nothing leaves your machine; the "Azure DevOps repo" is a local git repo in a temp folder.
"""
import json, os, re, subprocess, tempfile, time
from pathlib import Path
from urllib.parse import unquote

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


# Azure DevOps in demo mode: the repo's two existing pipelines, simulated runs and pull requests.
PIPELINES = {11: ("databricks-ci-cd", ["Validate bundle", "Deploy dev"]), 12: ("adf-ci-cd", ["Validate ADF", "Deploy dev"])}
ADO = {"runs": [], "prs": []}
STAGE_SECONDS = 4


def _run_view(run):
    """A simulated run: each stage takes a few seconds."""
    names = PIPELINES[run["pid"]][1]
    done = int((time.time() - run["t0"]) // STAGE_SECONDS)
    stages = [dict(type="Stage", name=n, order=i, state="completed" if i < done else "inProgress" if i == done else "pending",
                   result="succeeded" if i < done else None) for i, n in enumerate(names)]
    finished = done >= len(names)
    return stages, dict(id=run["id"], buildNumber=f"2026.{run['id']}", definition={"id": run["pid"], "name": PIPELINES[run["pid"]][0]},
                        status="completed" if finished else "inProgress", result="succeeded" if finished else None,
                        _links={"web": {"href": f"https://dev.azure.com/contoso/DataPlatform/_build/results?buildId={run['id']}"}})


def _queue(pid, branch):
    run = dict(id=1000 + len(ADO["runs"]), pid=pid, branch=branch, t0=time.time())
    ADO["runs"].append(run)
    return run


def ado_call(origin):
    def call(method, org, project, path, params=None, body=None):
        params = params or {}
        if path == "git/repositories":
            return {"value": [{"id": "r1", "name": "adf-databricks"}]}
        m = re.fullmatch(r"git/repositories/([^/]+)(?:/(refs|pullrequests))?", path)
        if m and not m.group(2):
            return {"id": "r1", "name": unquote(m.group(1))}
        if m and m.group(2) == "refs":
            heads = subprocess.run(["git", "--git-dir", str(origin), "for-each-ref", "--format=%(refname)", "refs/heads"],
                                   capture_output=True, text=True).stdout.split()
            return {"value": [{"name": h} for h in heads]}
        if m and method == "POST":
            pr = {"pullRequestId": 100 + len(ADO["prs"]), "sourceRefName": body["sourceRefName"],
                  "targetRefName": body["targetRefName"], "title": body["title"]}
            ADO["prs"].append(pr)
            return pr
        if m:
            return {"value": [p for p in ADO["prs"] if p["targetRefName"] == params.get("searchCriteria.targetRefName")]}
        if path == "build/definitions":
            return {"value": [{"id": i, "name": n, "path": "\\"} for i, (n, _) in PIPELINES.items()]}
        m = re.fullmatch(r"pipelines/(\d+)/runs", path)
        if m:
            branch = body["resources"]["repositories"]["self"]["refName"].removeprefix("refs/heads/")
            run = _queue(int(m.group(1)), branch)
            return {"id": run["id"], "name": f"2026.{run['id']}", "state": "inProgress",
                    "_links": {"web": {"href": f"https://dev.azure.com/contoso/DataPlatform/_build/results?buildId={run['id']}"}}}
        if path == "build/builds":
            branch = params["branchName"].removeprefix("refs/heads/")
            if branch.startswith("feature/") and not any(r["branch"] == branch for r in ADO["runs"]):
                _queue(11, branch)   # the push triggers the CI pipeline (trigger on feature/*)
            return {"value": [_run_view(r)[1] for r in reversed(ADO["runs"]) if r["branch"] == branch]}
        m = re.fullmatch(r"build/builds/(\d+)/timeline", path)
        if m:
            run = next(r for r in ADO["runs"] if r["id"] == int(m.group(1)))
            return {"records": _run_view(run)[0]}
        return {}
    return call


def enable():
    """Patch core so clone/sign-in/Databricks calls use local sample data."""
    from sp_to_mi import access, ado, core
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
    ado._call = ado_call(origin)
    core.create_variable_group = lambda org, project, name, values: None   # nothing leaves the machine

    def run_checks(org="", project="", repo="", branch="", mi_app_id=None, access_group=None, scopes=None):
        r = {k: (True, "demo") for k, *_ in access.REQUIREMENTS}
        r.update(dbx_cli=(True, "Databricks CLI v0.240.0 (demo)"), dbx_admin=(False, "you only see jobs shared with you"),
                 dbx_mi=(True, "found") if mi_app_id else (None, "enter the MI application ID to check"),
                 dbx_group=(False, "not in workspace") if access_group else (None, "enter the access group name to check"),
                 ado_library=(None, "can read variable groups; creating needs Creator role"))
        for k in access.CONFIRM:
            r[k] = (None, "confirm with your admin (can't be checked without making a change)")
        return r
    access.run_checks = run_checks
