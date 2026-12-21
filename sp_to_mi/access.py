"""
Prerequisites for SP to MI conversion: what every developer needs before starting, and a live,
read-only check of what they have.

    uv run sp2mi-access --scope dbx,adf,cicd --org O --project P --repo R --branch main
    (exit code 1 if anything mandatory is missing)

Scopes: dbx = Databricks workflows, adf = ADF pipelines, cicd = CI/CD pipelines.
Stages: setup / inventory / convert are mandatory to start; deploy is needed later (not blocking).
"""
import argparse, importlib.util, os, re, shutil, subprocess, sys

try:
    from sp_to_mi import core
except ImportError:  # inside the skill folder
    import core

SCOPES = {"dbx": "Databricks workflows", "adf": "ADF pipelines", "cicd": "CI/CD pipelines"}
ALL = set(SCOPES)
BLOCKING_STAGES = ("setup", "inventory", "convert")

# id, area, requirement, why, granted by / how, scopes, stage
REQUIREMENTS = [
    ("python", "Installation", "Python 3.10+", "runs the tool", "install Python / uv python install 3.11", ALL, "setup"),
    ("uv", "Installation", "uv", "installs and runs the tool", "pip install uv", ALL, "setup"),
    ("packages", "Installation", "Python packages installed", "the tool's libraries", "make setup (or make offline-install)", ALL, "setup"),
    ("git", "Installation", "git", "clone the repo and create the feature branch", "install git", ALL, "setup"),
    ("az", "Installation", "Azure CLI", "Entra ID sign-in to Azure DevOps", "install Azure CLI", ALL, "setup"),
    ("dbx_cli", "Installation", "Databricks CLI v0.218+", "all Databricks calls", "install the Databricks CLI", {"dbx"}, "setup"),
    ("az_login", "Sign-in", "Azure CLI signed in", "Azure DevOps access with your identity", "az login", ALL, "setup"),
    ("dbx_profile", "Sign-in", "Databricks CLI profile signed in", "Databricks access with your identity",
     "databricks auth login --host <url> -p <name>", {"dbx"}, "setup"),
    ("ado_token", "Azure DevOps", "Azure DevOps accepts your sign-in", "token for dev.azure.com",
     "your account must be in the ADO organisation", ALL, "inventory"),
    ("ado_repo", "Azure DevOps", "Reader on the repository", "clone the production branch", "ADO project admin", ALL, "inventory"),
    ("ado_branch", "Azure DevOps", "Production branch exists", "scan the right code", "check the branch name", ALL, "inventory"),
    ("ado_contribute", "Azure DevOps", "Contribute + Create branch on the repository", "push the feature branch",
     "ADO project admin", ALL, "convert"),
    ("ado_pr", "Azure DevOps", "Contribute to pull requests", "raise the PR into main/develop", "ADO project admin", ALL, "convert"),
    ("ado_library", "Azure DevOps", "Library access (Creator to store values)", "secret variable group for MI ID / groups",
     "ADO project admin", ALL, "deploy"),
    ("ado_service_conn", "Azure DevOps", "Service connection with workload identity federation / MI",
     "pipelines deploy without client secrets", "ADO project admin", {"cicd", "dbx"}, "deploy"),
    ("dbx_jobs", "Databricks", "Can list jobs (CAN_VIEW; admins see all)", "inventory of workflows", "workspace admin", {"dbx"}, "inventory"),
    ("dbx_admin", "Databricks", "Workspace admin (optional)", "see every job, not only shared ones", "workspace admin", {"dbx"}, "info"),
    ("dbx_mi", "Databricks", "Managed identity added to the workspace", "jobs can run as it", "workspace / account admin",
     {"dbx"}, "convert"),
    ("dbx_group", "Databricks", "Access group exists in the workspace", "replaces personal permissions", "account admin",
     {"dbx"}, "convert"),
    ("dbx_bundle", "Databricks", "Bundle validate available", "extra validation of bundle jobs", "Databricks CLI v0.218+",
     {"dbx"}, "optional"),
    ("dbx_sp_user", "Databricks", "'Service principal: User' role on the managed identity", "allowed to set run_as to it",
     "workspace / account admin", {"dbx"}, "deploy"),
    ("dbx_manage", "Databricks", "CAN_MANAGE on the jobs being changed", "update run_as and permissions",
     "job owner / workspace admin", {"dbx"}, "deploy"),
    ("adf_mi_role", "Azure", "ADF managed identity: Contributor on the Databricks workspace", "ADF linked service with MSI",
     "subscription owner", {"adf"}, "deploy"),
    ("ac_storage", "Azure", "Access Connector MI: Storage Blob Data Contributor on ADLS",
     "replace Spark OAuth service principals", "subscription owner", {"dbx"}, "deploy"),
    ("kv_access", "Azure", "Key Vault Secrets User for Databricks / ADF identities", "Key Vault-backed secret scopes",
     "Key Vault owner", {"dbx", "adf"}, "deploy"),
]
CONFIRM = {"ado_contribute", "ado_pr", "ado_service_conn", "dbx_sp_user", "dbx_manage", "adf_mi_role", "ac_storage", "kv_access"}


def _run(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return r.returncode == 0, (r.stdout or r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)


def _version(text):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def run_checks(org="", project="", repo="", branch="", mi_app_id=None, access_group=None, scopes=ALL):
    """Read-only checks. Returns {id: (status, detail)}; status True / False / None (confirm with admin).
    Never returns identity values."""
    r = {}
    v = sys.version_info
    r["python"] = (v >= (3, 10), f"{v.major}.{v.minor}.{v.micro}")
    ok, out = _run(["uv", "--version"]) if shutil.which("uv") else (False, "not installed")
    r["uv"] = (ok, out)
    def has(m):
        try:
            return importlib.util.find_spec(m) is not None
        except (ImportError, ValueError):
            return False
    missing = [m for m in ("azure.identity", "requests", "yaml", "streamlit", "pandas", "databricks.sdk") if not has(m)]
    r["packages"] = (not missing, "all present" if not missing else "missing: " + ", ".join(missing))
    ok, out = _run(["git", "--version"]) if shutil.which("git") else (False, "not installed")
    r["git"] = (ok, out)
    r["az"] = (bool(shutil.which("az")), "installed" if shutil.which("az") else "not installed")
    ok, _ = _run(["az", "account", "show", "-o", "none"]) if shutil.which("az") else (False, "")
    r["az_login"] = (ok, "signed in" if ok else "run: az login")

    try:
        core.token(core.ADO_RESOURCE)
        r["ado_token"] = (True, "token obtained")
        if org and project and repo:
            try:
                core._ado(org, project, repo, "?api-version=7.1")
                r["ado_repo"] = (True, repo)
                if branch:
                    refs = core._ado(org, project, repo, f"refs?filter=heads/{branch}&api-version=7.1").json().get("value", [])
                    r["ado_branch"] = (any(x["name"] == f"refs/heads/{branch}" for x in refs), branch)
            except SystemExit as e:
                r["ado_repo"] = (False, str(e)[:150])
        else:
            r["ado_repo"] = (None, "enter organisation, project and repository")
        try:
            import requests
            h = {"Authorization": f"Bearer {core.token(core.ADO_RESOURCE)}"}
            g = requests.get(f"https://dev.azure.com/{org}/{project}/_apis/distributedtask/variablegroups?api-version=7.1",
                             headers=h, timeout=30) if org and project else None
            r["ado_library"] = (None, "can read variable groups; creating needs Creator role" if g is not None and g.ok
                                else "confirm Library access")
        except Exception:  # noqa: BLE001
            r["ado_library"] = (None, "confirm Library access")
    except Exception as e:  # noqa: BLE001
        r["ado_token"] = (False, f"{type(e).__name__}: {str(e)[:120]}")

    if "dbx" in scopes:
        if shutil.which("databricks"):
            ok, out = _run(["databricks", "--version"])
            r["dbx_cli"] = (ok and _version(out) >= (0, 218, 0), out)
            me = core.dbx_cli(["current-user", "me"], check=False)
            r["dbx_profile"] = (bool(me), f"profile '{core.dbx_profile() or 'DEFAULT'}'" if me else
                                "run: databricks auth login --host <url> -p <name>")
            if me:
                r["dbx_admin"] = (any(g.get("display") == "admins" for g in me.get("groups", [])), "")
                r["dbx_jobs"] = (core.dbx_get(None, "/api/2.2/jobs/list", {"limit": 1}, check=False) is not None, "")
                if mi_app_id:
                    sp = core.dbx_get(None, "/api/2.0/preview/scim/v2/ServicePrincipals",
                                      {"filter": f'applicationId eq "{mi_app_id}"'}, check=False) or {}
                    r["dbx_mi"] = (bool(sp.get("Resources")), "found" if sp.get("Resources") else "not in workspace")
                else:
                    r["dbx_mi"] = (None, "enter the MI application ID to check")
                if access_group:
                    g = core.dbx_get(None, "/api/2.0/preview/scim/v2/Groups",
                                     {"filter": f'displayName eq "{access_group}"'}, check=False) or {}
                    r["dbx_group"] = (bool(g.get("Resources")), "found" if g.get("Resources") else "not in workspace")
                else:
                    r["dbx_group"] = (None, "enter the access group name to check")
            ok, _ = _run(["databricks", "bundle", "--help"])
            r["dbx_bundle"] = (ok, "")
        else:
            r["dbx_cli"] = (False, "not installed")
    for k in CONFIRM:
        r.setdefault(k, (None, "confirm with your admin (can't be checked without making a change)"))
    # anything not reached: say what to fix first
    for k in ("ado_repo", "ado_branch", "ado_library"):
        r.setdefault(k, (None, "fix 'Azure DevOps accepts your sign-in' first" if not r["ado_token"][0]
                         else "enter organisation, project, repository and branch"))
    dbx_first = "fix 'Databricks CLI' first" if not r.get("dbx_cli", (False,))[0] else "fix 'Databricks CLI profile signed in' first"
    for k in ("dbx_profile", "dbx_jobs", "dbx_admin", "dbx_mi", "dbx_group", "dbx_bundle"):
        r.setdefault(k, (None, dbx_first))
    return r


def evaluate(results, scopes, confirmed=()):
    """Rows for the prerequisites table, plus readiness. confirmed = ids the user ticked as confirmed."""
    rows = []
    for rid, area, what, why, who, req_scopes, stage in REQUIREMENTS:
        needed = bool(req_scopes & set(scopes))
        status, detail = results.get(rid, (None, "not checked"))
        if rid in confirmed and status is None:
            status, detail = True, "confirmed by you"
        mandatory = needed and stage in BLOCKING_STAGES
        state = ("not needed" if not needed else "ready" if status is True else
                 "missing" if status is False else "confirm")
        rows.append(dict(id=rid, area=area, requirement=what, needed_for=stage if needed else "-",
                         mandatory="yes" if mandatory else "no", status=state, detail=detail, why=why, how=who))
    blocking = [r for r in rows if r["mandatory"] == "yes" and r["status"] == "missing"]
    to_confirm = [r for r in rows if r["mandatory"] == "yes" and r["status"] == "confirm"]
    return rows, blocking, to_confirm


def access_request(rows, scopes):
    """Markdown a developer can send to their admin listing what's missing."""
    need = [r for r in rows if r["status"] in ("missing", "confirm") and r["needed_for"] != "-"]
    lines = ["# Access request - SP to MI conversion", "",
             "Scope: " + ", ".join(SCOPES[s] for s in scopes), "",
             "| Area | Access needed | Why | Who grants it | Needed for |", "|---|---|---|---|---|"]
    lines += [f"| {r['area']} | {r['requirement']} | {r['why']} | {r['how']} | {r['needed_for']} |" for r in need]
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    for k in ("org", "project", "repo", "branch"):
        ap.add_argument(f"--{k}", default="")
    ap.add_argument("--scope", default="dbx,adf,cicd", help="comma list of: dbx, adf, cicd")
    ap.add_argument("--access-group", default=None)
    ap.add_argument("--mi-app-id-env", default="MI_APPLICATION_ID", help="env var holding the MI app ID (optional)")
    ap.add_argument("--request-out", help="write an access request (markdown) for what's missing")
    a = ap.parse_args()
    scopes = [s for s in a.scope.split(",") if s in SCOPES]
    res = run_checks(a.org, a.project, a.repo, a.branch, os.getenv(a.mi_app_id_env), a.access_group, set(scopes))
    rows, blocking, to_confirm = evaluate(res, scopes)
    mark = {"ready": "OK     ", "missing": "MISSING", "confirm": "CONFIRM", "not needed": "  -    "}
    print(f"Prerequisites for: {', '.join(SCOPES[s] for s in scopes)}\n")
    for r in rows:
        print(f"  {mark[r['status']]} [{r['area']}] {r['requirement']}  ({r['needed_for']}, mandatory: {r['mandatory']})"
              + (f"  - {r['detail']}" if r["detail"] else ""))
    print(f"\n{'READY to start' if not blocking else f'NOT READY: {len(blocking)} mandatory item(s) missing'}"
          + (f"; {len(to_confirm)} to confirm with your admin" if to_confirm else ""))
    if a.request_out:
        open(a.request_out, "w").write(access_request(rows, scopes))
        print(f"Access request written to {a.request_out}")
    sys.exit(1 if blocking else 0)


if __name__ == "__main__":
    main()
