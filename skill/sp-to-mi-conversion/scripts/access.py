"""
Access needed for SP to MI conversion, plus a live check of what you have.
Run:  python -m sp_to_mi.access --org O --project P --repo R --branch main [--mi-app-id-env MI_APPLICATION_ID]
"""
import argparse, json, os, shutil, subprocess

try:
    from sp_to_mi import core
except ImportError:  # inside the skill folder
    import core

# (area, what, why, who grants it, needed for)
REQUIREMENTS = [
    ("Local tools", "Azure CLI signed in (az login)", "Entra ID sign-in to Azure DevOps", "you", "inventory"),
    ("Local tools", "Databricks CLI v0.218+ with a profile (databricks auth login --host <url> -p <name>)",
     "all Databricks calls run through your CLI profile", "you", "inventory"),
    ("Local tools", "git, Python 3.10+", "clone the repo, run the tool", "you", "inventory"),
    ("Azure DevOps", "Reader on the repository", "clone the production branch", "ADO project admin", "inventory"),
    ("Azure DevOps", "Contribute + Create branch on the repository", "push the feature branch", "ADO project admin", "convert"),
    ("Azure DevOps", "Contribute to pull requests", "raise the PR into main/develop", "ADO project admin", "convert"),
    ("Azure DevOps", "Library: Creator (or Administrator) on variable groups",
     "store MI ID / group values as secret variables", "ADO project admin", "convert (optional)"),
    ("Azure DevOps", "Service connection using workload identity federation or managed identity",
     "pipelines deploy without client secrets", "ADO project admin", "deploy"),
    ("Databricks", "Workspace user; CAN_VIEW on jobs (workspace admin sees all)", "list and read workflows",
     "workspace admin", "inventory"),
    ("Databricks", "Managed identity added to the workspace as a service principal (by its application ID)",
     "jobs can run as the managed identity", "workspace/account admin", "convert"),
    ("Databricks", "'Service principal: User' role on that managed identity",
     "you (or the pipeline) may set run_as to it", "workspace/account admin", "deploy"),
    ("Databricks", "CAN_MANAGE on the jobs being changed", "update run_as, notifications and permissions",
     "job owner / workspace admin", "deploy"),
    ("Databricks", "Access group exists (account group assigned to the workspace)",
     "replaces personal permissions", "account admin", "convert"),
    ("Azure", "ADF managed identity: Contributor on the Databricks workspace resource",
     "ADF linked service with authentication MSI", "Azure subscription owner", "deploy"),
    ("Azure", "Access Connector managed identity: Storage Blob Data Contributor on ADLS",
     "Unity Catalog storage credential instead of Spark OAuth SP", "Azure subscription owner", "manual items"),
    ("Azure", "Key Vault Secrets User for the Databricks / ADF identities", "Key Vault-backed secret scopes",
     "Key Vault owner", "deploy"),
]


def _run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.returncode == 0, (r.stdout or r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)


def check(org="", project="", repo="", branch="", mi_app_id=None):
    """Returns list of (check, ok: True/False/None, detail). Never prints identity values."""
    out = []
    ok, txt = _run(["az", "account", "show", "-o", "json"]) if shutil.which("az") else (False, "Azure CLI not installed")
    out.append(("Azure CLI signed in", ok, "signed in" if ok else txt[:150]))
    try:
        core.token(core.ADO_RESOURCE)
        out.append(("Azure DevOps token (Entra ID)", True, "token obtained"))
        if org and project and repo:
            r = core._ado(org, project, repo, "?api-version=7.1")  # repository details
            out.append(("Repository readable", True, r.json().get("name", repo)))
            if branch:
                refs = core._ado(org, project, repo, f"refs?filter=heads/{branch}&api-version=7.1").json().get("value", [])
                out.append((f"Branch '{branch}' exists", any(x["name"] == f"refs/heads/{branch}" for x in refs), ""))
    except SystemExit as e:
        out.append(("Repository readable", False, str(e)[:200]))
    except Exception as e:  # noqa: BLE001
        out.append(("Azure DevOps token (Entra ID)", False, f"{type(e).__name__}: {str(e)[:150]}"))
    out.append(("Create branch / push rights", None, "not checked without writing; confirm Contribute + Create branch"))

    if not shutil.which("databricks"):
        out.append(("Databricks CLI installed", False, "install the Databricks CLI"))
        return out
    ok, ver = _run(["databricks", "--version"])
    out.append(("Databricks CLI installed", ok, ver))
    me = core.dbx_cli(["current-user", "me"], check=False)
    out.append((f"Databricks profile '{core.dbx_profile() or 'DEFAULT'}' signed in", bool(me),
                "workspace " + (core.default_dbx_host() or "?") if me else "run: databricks auth login --host <url> -p <name>"))
    if me:
        admin = any(g.get("display") == "admins" for g in me.get("groups", []))
        out.append(("Workspace admin", admin, "admins see every job" if admin else "you only see jobs shared with you"))
        jl = core.dbx_get(None, "/api/2.2/jobs/list", {"limit": 1}, check=False)
        out.append(("Can list jobs", jl is not None, ""))
        if mi_app_id:
            sp = core.dbx_get(None, "/api/2.0/preview/scim/v2/ServicePrincipals",
                              {"filter": f'applicationId eq "{mi_app_id}"'}, check=False) or {}
            out.append(("Managed identity added to workspace", bool(sp.get("Resources")), "found" if sp.get("Resources") else
                        "add the managed identity as a service principal"))
        ok, _ = _run(["databricks", "bundle", "--help"])
        out.append(("Bundle validate available", ok, ""))
    out.append(("'Service principal: User' role on the MI", None, "confirm with your workspace admin"))
    return out


def main():
    ap = argparse.ArgumentParser()
    for k in ("org", "project", "repo", "branch"):
        ap.add_argument(f"--{k}", default="")
    ap.add_argument("--mi-app-id-env", default="MI_APPLICATION_ID", help="env var holding the MI app ID (optional)")
    a = ap.parse_args()
    print("Access needed:")
    for area, what, why, who, when in REQUIREMENTS:
        print(f"  [{area}] {what}\n      why: {why} | grants: {who} | for: {when}")
    print("\nYour access:")
    for name, ok, detail in check(a.org, a.project, a.repo, a.branch, os.getenv(a.mi_app_id_env)):
        mark = {True: "OK  ", False: "MISSING", None: "CHECK"}[ok]
        print(f"  {mark:8} {name}  {detail}")


if __name__ == "__main__":
    main()
