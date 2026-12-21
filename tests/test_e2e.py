"""Offline end-to-end test: builds a sample repo, runs inventory + selective convert, checks results.
No Azure access needed (clone/token are stubbed with a local bare repo)."""
import csv, json, os, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sp_to_mi import core  # noqa: E402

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
                     "access_control_list": [{"user_name": "a.b@contoso.com", "permission_level": "IS_OWNER"}]}}),
    "pipeline/pl_sales.json": json.dumps({"name": "pl_sales", "properties": {"activities": [
        {"name": "nb", "type": "DatabricksNotebook", "linkedServiceName": {"referenceName": "ls_dbx"}},
        {"name": "mail", "type": "WebActivity", "typeProperties": {"body": {"to": "ops@contoso.com"}}}]}}),
    "linkedService/ls_dbx.json": json.dumps({"name": "ls_dbx", "properties": {"type": "AzureDatabricks",
        "typeProperties": {"domain": "https://adb-1.azuredatabricks.net", "accessToken": {"type": "AzureKeyVaultSecret"},
                           "workspaceResourceId": "/subscriptions/x/rg/w"}}}),
    "factory/adf.json": json.dumps({"name": "adf", "type": "Microsoft.DataFactory/factories", "properties": {"globalParameters": {}}}),
    "azure-pipelines.yml": "trigger: none\nsteps:\n  - script: echo notify ops.person@contoso.com\n",
}
SECRETS = dict(MI_APPLICATION_ID="11111111-2222-3333-4444-555555555555",
               NOTIFICATION_GROUP="dataops@contoso.com", DBX_ACCESS_GROUP="dbx-admins")


def sh(*a, cwd=None):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


def main():
    tmp = Path(tempfile.mkdtemp()); os.chdir(tmp)
    sh("git", "init", "-q", "--bare", "origin.git"); sh("git", "init", "-q", "-b", "main", "seed")
    for f, c in SAMPLE.items():
        Path("seed", f).parent.mkdir(parents=True, exist_ok=True); Path("seed", f).write_text(c)
    env = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    os.environ.update(env)
    sh("git", "add", ".", cwd="seed"); sh("git", "commit", "-qm", "init", cwd="seed")
    sh("git", "push", "-q", str(tmp / "origin.git"), "main", cwd="seed")

    core.token = lambda r: "x"
    core.clone = lambda o, p, r, b, d: sh("git", "clone", "-q", "--branch", b, str(tmp / "origin.git"), d)

    sys.argv = ["x", "inventory", "--org", "o", "--project", "p", "--repo", "R", "--branch", "main"]
    core.main()
    rows = list(csv.DictReader(open("inventory.csv")))
    assert len(rows) == 6, rows
    for r in rows:
        r["convert"] = "Y" if r["name"] != "sales_etl_backup" else ""
    with open("inventory.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)

    os.environ.update(SECRETS)
    sys.argv = ["x", "convert", "--org", "o", "--project", "p", "--repo", "R", "--branch", "main",
                "--selection", "inventory.csv", "--feature-branch", "mi-test", "--yes", "--push"]
    core.main()

    repo = tmp / "work" / "R"
    jobs = (repo / "resources/jobs.yml").read_text()
    assert "service_principal_name: ${var.mi_application_id}" in jobs
    assert "/Users/john.smith@contoso.com/etl" in jobs, "personal path must not be rewritten"
    assert jobs.count("user_name: john.smith@contoso.com") == 1, "unselected backup job must stay untouched"
    fin = json.loads((repo / "databricks/jobs/finance.json").read_text())
    assert fin["run_as"] == {"service_principal_name": "__MI_APPLICATION_ID__"} and "job_id" not in fin
    assert json.loads((repo / "linkedService/ls_dbx.json").read_text())["properties"]["typeProperties"]["authentication"] == "MSI"
    assert Path("payloads/finance.reset.json").exists()
    for p in list(repo.rglob("*")) + list(Path("payloads").rglob("*")):
        if ".git" not in p.parts and p.is_file():
            assert not any(v in p.read_text() for v in SECRETS.values()), f"secret leaked in {p}"
    assert "feature/mi-test" in subprocess.run(["git", "--git-dir", "origin.git", "branch"], capture_output=True, text=True).stdout
    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
