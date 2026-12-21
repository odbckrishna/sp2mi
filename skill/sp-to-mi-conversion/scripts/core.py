#!/usr/bin/env python3
"""
Managed identity migration for Azure DevOps repos holding ADF pipelines, CI/CD pipelines
and Databricks workflows.  Two steps:

  1. inventory  - list every object (Databricks workflows, ADF pipelines calling Databricks,
                  ADF Databricks linked services, CI pipelines), what identity problems each has,
                  and hints for backup / decommissioned / workspace-only jobs. Writes inventory.csv.
  2. convert    - converts ONLY the objects you select, on a feature branch you name.
                  Managed identity / emails / groups are entered hidden and never written to the
                  repo: code gets variable references, values go to a secret ADO variable group.

Sign-in is Entra ID (Azure SSO) through DefaultAzureCredential (az login, or a managed identity
on the build agent). No PATs.

  pip install azure-identity requests
  az login

  # Step 1: inventory (optionally compare with the live Databricks workspace)
  python ado_mi_scanner.py inventory --org ORG --project PROJ --repo REPO --branch main \
      [--databricks-host https://adb-123.azuredatabricks.net]

  # Step 2: put Y in the 'convert' column of inventory.csv (or pass --select 1,4,7-9), then
  python ado_mi_scanner.py convert --org ORG --project PROJ --repo REPO --branch main \
      --selection inventory.csv [--create-variable-group] [--push]
  (with neither --selection nor --select it shows the list and asks which numbers to convert)
"""
import argparse, contextlib, csv, getpass, json, os, re, shutil, subprocess, sys, tempfile, threading
from pathlib import Path

ADO_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798/.default"   # Azure DevOps
DBX_RESOURCE = "2ff814a6-3304-4ab8-85cb-cd0e6f879c1d/.default"   # Azure Databricks

VARS = {  # bundle var -> (ADO secret variable, prompt)
    "mi_application_id":  ("MI_APPLICATION_ID",  "Managed identity application (client) ID"),
    "notification_group": ("NOTIFICATION_GROUP", "Notification group email address"),
    "dbx_access_group":   ("DBX_ACCESS_GROUP",   "Databricks access group name"),
}
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Emails that are NOT part of a workspace path like /Users/john@x.com/notebook (those must not be replaced)
EMAIL_SUB_RE = re.compile(r"(?<![A-Za-z0-9._%+-])(?<!Users/)[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
USER_PATH_RE = re.compile(r"/Users/[^/\s\"']+@")

# ---- Databricks Jobs API 2.2 (POST /api/2.2/jobs/reset, /jobs/create) - JobSettings fields
JOB_SETTINGS_FIELDS = {
    "name", "description", "email_notifications", "webhook_notifications", "notification_settings",
    "timeout_seconds", "health", "schedule", "trigger", "triggers", "continuous", "max_concurrent_runs",
    "tasks", "job_clusters", "git_source", "tags", "format", "queue", "parameters", "run_as", "edit_mode",
    "deployment", "environments", "budget_policy_id", "usage_policy_id", "performance_target",
    "parent_path", "environment_variables", "max_retries", "min_retry_interval_millis",
    "retry_on_timeout", "disable_auto_optimization"}
READ_ONLY_FIELDS = {"job_id", "created_time", "creator_user_name", "run_as_user_name", "run_as_owner",
                    "effective_budget_policy_id", "effective_usage_policy_id", "trigger_state", "has_more"}
EMAIL_NOTIFY_FIELDS = {"on_start", "on_success", "on_failure", "on_duration_warning_threshold_exceeded",
                       "on_streaming_backlog_exceeded", "on_maintenance_start", "on_maintenance_complete",
                       "no_alert_for_skipped_runs"}
RUN_AS_FIELDS = {"user_name", "service_principal_name", "group_name"}
ACL_PRINCIPALS = {"user_name", "group_name", "service_principal_name"}
ACL_LEVELS = {"CAN_VIEW", "CAN_MANAGE_RUN", "IS_OWNER", "CAN_MANAGE"}
STALE_RE = re.compile(r"(backup|bkp|\bbak\b|_bak|_old|old_|deprecat|decom|archive|unused|\btmp\b|_tmp|copy of|_copy|_v\d+_old)", re.I)
SP_RE = re.compile(r"(client[_-]?secret|ARM_CLIENT_SECRET|AZURE_CLIENT_SECRET|servicePrincipalKey|"
                   r"servicePrincipalId|fs\.azure\.account\.oauth2|dapi[0-9a-f]{32})", re.I)
INV_FIELDS = ["no", "id", "type", "name", "file", "identity_issues", "mi_candidate", "status_hint",
              "in_workspace", "workspace_job_id", "last_run", "convert"]


# ------------------------------------------------------------------ identity include / exclude
GUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
SP_ID_RE = re.compile(r"(service_principal_name|servicePrincipalId|client[_-]?id|ARM_CLIENT_ID|AZURE_CLIENT_ID|"
                      r"applicationId|application_id)[\"'\s:=]+[\"']?(" + GUID + r")", re.I)
ALLOWED = None   # None = convert every identity; else set of identity keys (hashes) the user included
_SCOPE, _UNSET = threading.local(), object()


@contextlib.contextmanager
def identity_filter(keys):
    """Use this identity filter (set of keys; None = every identity) for one operation in this thread, then put
    the previous one back. The UI serves several sessions from one process, each in its own thread, so one
    session's exclusions never apply to another's and nothing is left behind. Outside it, ALLOWED applies (CLI)."""
    prev = getattr(_SCOPE, "keys", _UNSET)
    _SCOPE.keys = keys
    try:
        yield
    finally:
        if prev is _UNSET:
            del _SCOPE.keys
        else:
            _SCOPE.keys = prev


def ident_key(value):
    """Stable, non-reversible key for an identity, so lists never hold raw IDs or emails."""
    import hashlib
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()[:16]


def mask_id(v):
    return mask(v) if "@" in v else f"{v[:4]}…{v[-4:]}"


def allowed(value):
    keys = getattr(_SCOPE, "keys", _UNSET)
    keys = ALLOWED if keys is _UNSET else keys
    return keys is None or ident_key(value) in keys


def read_identity_filter(path):
    """identities.csv -> (included keys, number excluded). Rows with convert=N are excluded."""
    with open(path) as f:
        rows = list(csv.DictReader(f))
    keys = {r["key"] for r in rows if r.get("convert", "Y").strip().upper() not in ("N", "NO")}
    return keys, len(rows) - len(keys)


def load_identity_filter(path):
    """identities.csv from inventory: rows with convert=N are excluded, everything else included."""
    global ALLOWED
    ALLOWED, excluded = read_identity_filter(path)
    return excluded


def collect_identities(root):
    """Every service principal app ID and email found in the repo (not personal /Users paths)."""
    found = {}
    for p in Path(root).rglob("*"):
        if ".git" in p.parts or not p.is_file() or p.suffix.lower() not in (".json", ".yml", ".yaml", ".py", ".sql", ".tf", ".ps1", ".sh"):
            continue
        rel, text = str(p.relative_to(root)), p.read_text(encoding="utf-8", errors="ignore")
        hits = [(m.group(2), "service principal (app ID)") for m in SP_ID_RE.finditer(text)]
        hits += [(e, "email") for e in EMAIL_SUB_RE.findall(text)]
        for v, kind in hits:
            k = ident_key(v)
            d = found.setdefault(k, dict(key=k, identity=mask_id(v), kind=kind, occurrences=0, files=set()))
            d["occurrences"] += 1; d["files"].add(rel)
    rows = sorted(found.values(), key=lambda d: (d["kind"], -d["occurrences"]))
    for d in rows:
        d["files"] = "; ".join(sorted(d["files"]))
        d["convert"] = "Y"
    return rows


def mask(e):
    u, _, d = e.partition("@")
    return f"{u[:1]}***@{d}"


# ------------------------------------------------------------------ auth / git
_cred = None


def in_databricks_runtime():
    return bool(os.getenv("DATABRICKS_RUNTIME_VERSION"))


def credential():
    """Managed identity first. No service principal secrets are ever used.
      SP2MI_AUTH=service_credential : Databricks job/notebook -> Unity Catalog service credential
                                      (Access Connector managed identity), name in SP2MI_SERVICE_CREDENTIAL
      SP2MI_AUTH=managed_identity   : Azure VM / self-hosted build agent managed identity
                                      (user-assigned: client ID in SP2MI_MI_CLIENT_ID)
      SP2MI_AUTH=user               : your own Entra ID sign-in (az login) for local development
      SP2MI_AUTH=auto (default)     : service_credential inside Databricks if configured, else MI / az login
    """
    mode = os.getenv("SP2MI_AUTH", "auto").lower()
    sc = os.getenv("SP2MI_SERVICE_CREDENTIAL")
    if mode == "service_credential" or (mode == "auto" and sc and in_databricks_runtime()):
        from databricks.sdk.runtime import dbutils
        return dbutils.credentials.getServiceCredentialsProvider(sc)
    if mode == "managed_identity":
        from azure.identity import ManagedIdentityCredential
        return ManagedIdentityCredential(client_id=os.getenv("SP2MI_MI_CLIENT_ID") or None)
    from azure.identity import AzureCliCredential, ChainedTokenCredential, ManagedIdentityCredential
    if mode == "user":
        return AzureCliCredential()
    # auto: managed identity if present, else your az login. EnvironmentCredential (SP secret) is excluded.
    return ChainedTokenCredential(ManagedIdentityCredential(client_id=os.getenv("SP2MI_MI_CLIENT_ID") or None),
                                  AzureCliCredential())


def token(resource):
    global _cred
    if _cred is None:
        _cred = credential()
    return _cred.get_token(resource).token


def git(args, cwd=None, auth=False):
    pre = ["git"] + (["-c", f"http.extraHeader=Authorization: Bearer {token(ADO_RESOURCE)}"] if auth else [])
    r = subprocess.run(pre + args, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"git {args[0]} failed: {r.stderr.strip()}")
    return r.stdout.strip()


# Repo access mode. "git" needs the git CLI (local). "rest" uses only the Azure DevOps REST API, so it
# works where git may not exist (Databricks Apps). "auto" picks git locally, rest inside Databricks Apps.
def in_databricks_app():
    return bool(os.getenv("DATABRICKS_APP_PORT") or os.getenv("DATABRICKS_APP_NAME"))


def repo_mode():
    m = os.getenv("SP2MI_REPO_MODE", "auto").lower()
    if m == "auto":
        return "rest" if in_databricks_app() or not shutil.which("git") else "git"
    return m


_rest = {}   # dest -> dict(base_commit, org, project, repo, message)


def _ado(org, project, repo, path, method="GET", **kw):
    import requests
    h = {"Authorization": f"Bearer {token(ADO_RESOURCE)}"}
    url = f"https://dev.azure.com/{org}/{project}/_apis/git/repositories/{repo}" + (path if path.startswith("?") else "/" + path)
    r = requests.request(method, url, headers=h, timeout=120, **kw)
    if r.status_code >= 300:
        sys.exit(f"Azure DevOps {path.split('?')[0]} failed ({r.status_code}): {r.text[:300]}")
    return r


def clone(org, project, repo, branch, dest):
    if repo_mode() == "git":
        git(["clone", "--branch", branch, f"https://dev.azure.com/{org}/{project}/_git/{repo}", dest], auth=True)
        return
    import io, zipfile
    refs = _ado(org, project, repo, f"refs?filter=heads/{branch}&api-version=7.1").json().get("value", [])
    ref = next((r for r in refs if r["name"] == f"refs/heads/{branch}"), None)
    if not ref:
        sys.exit(f"Branch '{branch}' not found")
    z = _ado(org, project, repo, "items", params={
        "scopePath": "/", "recursionLevel": "Full", "versionDescriptor.version": ref["objectId"],
        "versionDescriptor.versionType": "commit", "$format": "zip", "download": "true", "api-version": "7.1"})
    zipfile.ZipFile(io.BytesIO(z.content)).extractall(dest)
    shutil.copytree(dest, dest + "__base")   # snapshot used to compute the push
    _rest[dest] = dict(base_commit=ref["objectId"], org=org, project=project, repo=repo)


def start_branch(dest, name):
    if repo_mode() == "git":
        git(["checkout", "-b", name], cwd=dest)


def commit(dest, message):
    if repo_mode() == "git":
        git(["add", "-A"], cwd=dest)
        git(["commit", "-m", message], cwd=dest)
    else:
        _rest[dest]["message"] = message


def rest_changes(base, new):
    """Files added or edited between the snapshot and the working copy (ADO push 'changes' list)."""
    out = []
    for p in sorted(Path(new).rglob("*")):
        if not p.is_file() or ".git" in p.parts:
            continue
        rel = p.relative_to(new).as_posix()
        old = Path(base, rel)
        data = p.read_text(encoding="utf-8")
        if old.exists() and old.read_text(encoding="utf-8") == data:
            continue
        out.append({"changeType": "edit" if old.exists() else "add", "item": {"path": "/" + rel},
                    "newContent": {"content": data, "contentType": "rawtext"}})
    return out


def push(dest, feature):
    if repo_mode() == "git":
        git(["push", "-u", "origin", feature], cwd=dest, auth=True)
        return
    st = _rest[dest]
    changes = rest_changes(dest + "__base", dest)
    body = {"refUpdates": [{"name": f"refs/heads/{feature}", "oldObjectId": "0" * 40}],
            "commits": [{"comment": st.get("message", "SP to MI conversion"), "changes": changes,
                         "parents": [st["base_commit"]]}]}
    _ado(st["org"], st["project"], st["repo"], "pushes?api-version=7.1", method="POST", json=body)


def dbx_headers():
    """Inside Databricks Apps: the app's own identity (auto-injected). Locally: Entra ID sign-in."""
    if in_databricks_app() or in_databricks_runtime():   # app identity / job run_as identity
        from databricks.sdk.core import Config
        return Config().authenticate()
    return {"Authorization": f"Bearer {token(DBX_RESOURCE)}"}


def dbx_profile():
    return os.getenv("DATABRICKS_CONFIG_PROFILE") or os.getenv("SP2MI_DBX_PROFILE") or ""


def dbx_mode():
    """'cli' = local Databricks CLI (databricks auth login, profile in ~/.databrickscfg).
    'rest' = direct REST (inside Databricks Apps / jobs, or Entra ID sign-in locally)."""
    m = os.getenv("SP2MI_DBX_MODE", "auto").lower()
    if m == "auto":
        return "cli" if shutil.which("databricks") and not (in_databricks_app() or in_databricks_runtime()) else "rest"
    return m


def dbx_cli(args, check=True):
    cmd = ["databricks"] + args + (["-p", dbx_profile()] if dbx_profile() else []) + ["-o", "json"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        if check:
            raise RuntimeError(f"databricks {' '.join(args[:3])} failed: {r.stderr.strip()[:300]}")
        return None
    return json.loads(r.stdout) if r.stdout.strip() else {}


def dbx_get(host, path, params=None, check=True):
    """GET a Databricks REST endpoint through the CLI (local) or HTTP (in Databricks)."""
    from urllib.parse import urlencode
    if dbx_mode() == "cli":
        return dbx_cli(["api", "get", path + ("?" + urlencode(params) if params else "")], check=check)
    import requests
    r = requests.get(f"{host}{path}", headers=dbx_headers(), params=params, timeout=60)
    if not r.ok:
        if check: r.raise_for_status()
        return None
    return r.json()


def default_dbx_host():
    if dbx_mode() == "cli":
        d = dbx_cli(["auth", "describe"], check=False) or {}
        h = (d.get("details") or {}).get("host") or d.get("host") or ""
        return h.rstrip("/") or None
    h = os.getenv("DATABRICKS_HOST", "") if (in_databricks_app() or in_databricks_runtime()) else ""
    if not h and in_databricks_runtime():
        try:
            from databricks.sdk.core import Config
            h = Config().host or ""
        except Exception:  # noqa: BLE001
            h = ""
    return (h if h.startswith("http") else f"https://{h}") if h else None


# ------------------------------------------------------------------ discovery
def yaml_job_blocks(lines):
    """Return {job_key: (start, end)} for jobs under a 'jobs:' key in a bundle YAML."""
    out = []
    for i, l in enumerate(lines):
        m = re.match(r"^(\s*)jobs:\s*$", l)
        if not m:
            continue
        base, child = len(m.group(1)), None
        j = i + 1
        while j < len(lines):
            s = lines[j]
            if not s.strip() or s.lstrip().startswith("#"):
                j += 1; continue
            ind = len(s) - len(s.lstrip())
            if ind <= base:
                break
            if child is None:
                child = ind
            if ind == child and re.match(r"^\s*[\w.-]+:\s*$", s):
                out.append([s.strip()[:-1], j, None])
            j += 1
        for k in range(len(out)):
            if out[k][2] is None:
                out[k][2] = out[k + 1][1] if k + 1 < len(out) and out[k + 1][1] < j else j
    return {k: (s, e) for k, s, e in out}


def issues_of(text):
    iss = []
    if re.search(r'run_as["\s:{]*\s*\n?\s*"?user_name', text): iss.append("runs as a person")
    users = len(re.findall(r'"?user_name"?\s*:\s*"?[^\s"]+@', text))
    run_as_users = len(re.findall(r'run_as["\s:{]*\s*\n?\s*"?user_name', text))
    if users > run_as_users: iss.append("user permissions")
    n = len(EMAIL_SUB_RE.findall(text))
    if n: iss.append(f"{n} hardcoded email(s)")
    if USER_PATH_RE.search(text): iss.append("code in a personal /Users folder (move to shared folder - MANUAL)")
    if SP_RE.search(text): iss.append("service principal secret/ID or PAT")
    return iss


def walk_activities(acts):
    for a in acts or []:
        yield a
        tp = a.get("typeProperties", {})
        for k in ("activities", "ifTrueActivities", "ifFalseActivities", "defaultActivities"):
            yield from walk_activities(tp.get(k))
        for c in tp.get("cases", []) or []:
            yield from walk_activities(c.get("activities"))


def discover(root):
    items, root = [], Path(root)
    adf_ls_users = {}
    for p in sorted(root.rglob("*")):
        if ".git" in p.parts or not p.is_file() or p.suffix.lower() not in (".yml", ".yaml", ".json"):
            continue
        rel, text = str(p.relative_to(root)), p.read_text(encoding="utf-8", errors="ignore")
        if p.suffix.lower() == ".json":
            try:
                d = json.loads(text)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            props = d.get("properties", {}) if isinstance(d.get("properties"), dict) else {}
            if "activities" in props:                                   # ADF pipeline
                dbx = [a for a in walk_activities(props["activities"]) if str(a.get("type", "")).startswith("Databricks")]
                if not dbx and not EMAIL_RE.search(text):
                    continue
                for a in dbx:
                    ls = a.get("linkedServiceName", {}).get("referenceName")
                    if ls: adf_ls_users.setdefault(ls, set()).add(d.get("name", p.stem))
                items.append(dict(id=f"ADF_PIPELINE:{rel}", type="ADF pipeline -> Databricks" if dbx else "ADF pipeline",
                                  name=d.get("name", p.stem), file=rel, iss=issues_of(text),
                                  paused=False, scheduled=None))
            elif props.get("type") == "AzureDatabricks":                 # ADF linked service
                tp = props.get("typeProperties", {})
                auth = "MSI" if tp.get("authentication") == "MSI" else ("UAMI" if tp.get("credential") else "PAT/SP")
                items.append(dict(id=f"ADF_LINKED_SERVICE:{rel}", type="ADF Databricks linked service",
                                  name=d.get("name", p.stem), file=rel,
                                  iss=[] if auth != "PAT/SP" else ["token/SP auth"], paused=False, scheduled=None))
            elif "tasks" in d or "tasks" in d.get("settings", {}):        # Databricks job JSON
                s = d.get("settings", d)
                iss = issues_of(text)
                if not s.get("run_as") and "runs as a person" not in iss:
                    iss.insert(0, "runs as a person (creator, no run_as set)")
                items.append(dict(id=f"DBX_JOB_JSON:{rel}", type="Databricks workflow (JSON)",
                                  name=s.get("name", p.stem), file=rel, iss=iss,
                                  paused=(s.get("schedule") or {}).get("pause_status") == "PAUSED",
                                  scheduled=bool(s.get("schedule") or s.get("trigger") or s.get("continuous"))))
        else:
            lines = text.splitlines(keepends=True)
            blocks = yaml_job_blocks(lines)
            if blocks and re.search(r"^\s*tasks\s*:", text, re.M):         # bundle jobs
                for key, (s, e) in blocks.items():
                    blk = "".join(lines[s:e])
                    nm = re.search(r"^\s+name:\s*(.+)$", blk, re.M)
                    items.append(dict(id=f"DBX_BUNDLE_JOB:{rel}#{key}", type="Databricks workflow (bundle)",
                                      name=(nm.group(1).strip().strip("'\"") if nm else key), file=rel,
                                      iss=issues_of(blk), paused="PAUSED" in blk,
                                      scheduled=bool(re.search(r"^\s+(schedule|trigger|continuous):", blk, re.M))))
            elif re.search(r"^\s*(steps|stages|trigger|pool)\s*:", text, re.M):  # CI pipeline
                iss = issues_of(text)
                if re.search(r"(azureSubscription|connectedServiceName)", text): iss.append("check service connection uses federation")
                items.append(dict(id=f"CI_PIPELINE:{rel}", type="CI/CD pipeline", name=p.stem, file=rel,
                                  iss=iss, paused=False, scheduled=None))
    for it in items:
        hints = []
        if STALE_RE.search(it["name"]) or STALE_RE.search(it["file"]): hints.append("looks like backup/old")
        if it["paused"]: hints.append("schedule paused")
        if it["scheduled"] is False: hints.append("no schedule (manual or ADF-triggered)")
        if it["type"].startswith("ADF Databricks linked"):
            used = sorted(adf_ls_users.get(it["name"], []))
            hints.append(f"shared by {len(used)} pipeline(s)" if used else "not used by any pipeline")
        it["status_hint"] = "; ".join(hints) or "active"
    return items


# ------------------------------------------------------------------ live workspace
def workspace_jobs(host):
    jobs, page = [], None
    while True:
        params = {"limit": 100, **({"page_token": page} if page else {})}
        d = dbx_get(host, "/api/2.2/jobs/list", params)
        jobs += d.get("jobs", [])
        page = d.get("next_page_token")
        if not d.get("has_more") or not page: break
    out = {}
    import datetime
    for j in jobs:
        s, last = j.get("settings", {}), ""
        r = dbx_get(host, "/api/2.2/jobs/runs/list", {"job_id": j["job_id"], "limit": 1}, check=False) or {}
        if r.get("runs"):
            last = datetime.datetime.fromtimestamp(r["runs"][0]["start_time"] / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
        out[s.get("name", "")] = dict(job_id=j["job_id"], last_run=last or "never",
                                      run_as=j.get("run_as_user_name", ""),
                                      paused=(s.get("schedule") or {}).get("pause_status") == "PAUSED")
    return out


# ------------------------------------------------------------------ inventory command
def cmd_inventory(a):
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, a.repo)
        print(f"Cloning {a.repo} @ {a.branch} ...")
        clone(a.org, a.project, a.repo, a.branch, dest)
        items = discover(dest)
        idents = collect_identities(dest)
    ident_out = getattr(a, "identities_out", None) or os.path.join(os.path.dirname(os.path.abspath(a.out)), "identities.csv")
    with open(ident_out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["key", "identity", "kind", "occurrences", "files", "convert"])
        w.writeheader(); w.writerows(idents)
    a.identity_count = (len(idents), sum(1 for i in idents if i["kind"].startswith("service")))
    a.databricks_host = a.databricks_host or default_dbx_host()
    ws = workspace_jobs(a.databricks_host.rstrip("/")) if a.databricks_host else None
    rows = []
    matched = set()
    for it in items:
        r = dict(id=it["id"], type=it["type"], name=it["name"], file=it["file"],
                 identity_issues="; ".join(it["iss"]) or "none", status_hint=it["status_hint"],
                 in_workspace="", workspace_job_id="", last_run="", convert="")
        if ws is not None and it["type"].startswith("Databricks workflow"):
            hit = next((n for n in ws if n == it["name"] or n.endswith(" " + it["name"]) or n.endswith("]" + it["name"])), None)
            if hit:
                matched.add(hit); w = ws[hit]
                r.update(in_workspace="Y", workspace_job_id=w["job_id"], last_run=w["last_run"])
            else:
                r.update(in_workspace="N (not deployed?)")
        rows.append(r)
    if ws is not None:   # jobs that exist only in the workspace: candidates for review / decommission
        for n, w in ws.items():
            if n in matched: continue
            iss = ["runs as a person"] if w["run_as"] and "@" in w["run_as"] else []
            rows.append(dict(id=f"WORKSPACE_ONLY:{w['job_id']}", type="Databricks workflow (workspace only)",
                             name=n, file="", identity_issues="; ".join(iss) or "none",
                             status_hint="not in repo: backup/decommission candidate" + ("; paused" if w["paused"] else ""),
                             in_workspace="Y", workspace_job_id=w["job_id"], last_run=w["last_run"], convert=""))
    for i, r in enumerate(rows, 1):
        r["no"] = i
        r["mi_candidate"] = "Y" if is_candidate(r["identity_issues"]) else "N"
        r["convert"] = ""
    with open(a.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=INV_FIELDS); w.writeheader(); w.writerows(rows)
    print_table(rows)
    report = build_report(rows, a)
    Path(a.report).write_text(report)
    print("\n" + report)
    print(f"Inventory: {a.out}   Report: {a.report}\nPut Y in the 'convert' column for what to convert.")
    print(f"Identities: {ident_out}  (set convert=N to exclude an identity from every file)")
    return rows, report


SP_ISSUES = ("runs as a person", "service principal", "token/SP auth", "user permissions")


def is_inactive(hint):
    return any(k in hint for k in ("backup", "paused", "not used", "not in repo"))


def is_candidate(issues):
    return any(k in issues for k in SP_ISSUES) or "email" in issues


def build_report(rows, a):
    """Pre-conversion report: what exists, what can move to managed identity, what to retire."""
    def n(pred): return sum(1 for r in rows if pred(r))
    types = {}
    for r in rows:
        t = types.setdefault(r["type"], [0, 0, 0, 0])
        t[0] += 1
        t[1] += any(k in r["identity_issues"] for k in SP_ISSUES)
        t[2] += "email" in r["identity_issues"]
        t[3] += is_inactive(r["status_hint"])
    L = [f"# Managed identity migration - pre-conversion report",
         f"Repo: {a.org}/{a.project}/{a.repo}   Branch: {a.branch}" +
         (f"   Workspace: {a.databricks_host}" if getattr(a, "databricks_host", None) else "   Workspace: not compared"),
         "",
         f"- Objects found: {len(rows)}",
         *([f"- Identities found: {a.identity_count[0]} ({a.identity_count[1]} service principal IDs, "
            f"{a.identity_count[0] - a.identity_count[1]} emails) - include/exclude in identities.csv"]
           if getattr(a, "identity_count", None) else []),
         f"- Need changes (MI candidates): {n(lambda r: r['mi_candidate'] == 'Y')}",
         f"  - Service principal / person identity -> managed identity: {n(lambda r: any(k in r['identity_issues'] for k in SP_ISSUES))}",
         f"  - Hardcoded emails -> group variable: {n(lambda r: 'email' in r['identity_issues'])}",
         f"  - Need manual work (personal folders, SP secrets, PATs, ADF linked service): "
         f"{n(lambda r: 'MANUAL' in r['identity_issues'] or 'service principal' in r['identity_issues'] or 'token/SP' in r['identity_issues'])}",
         f"- Already compliant: {n(lambda r: r['mi_candidate'] == 'N')}",
         f"- Likely backup / old / paused / unused / not in repo: {n(lambda r: is_inactive(r['status_hint']))}",
         f"- In workspace but not in repo: {n(lambda r: r['id'].startswith('WORKSPACE_ONLY'))}",
         f"- In repo but not deployed: {n(lambda r: r['in_workspace'].startswith('N'))}",
         "", "| Type | Total | SP/person -> MI | Emails | Backup/old/unused |", "|---|---|---|---|---|"]
    L += [f"| {t} | {v[0]} | {v[1]} | {v[2]} | {v[3]} |" for t, v in types.items()]
    L += ["", "Recommendation: convert active MI candidates; review 'not active' and workspace-only "
          "objects for decommission before converting them."]
    return "\n".join(L) + "\n"


def print_table(rows):
    print(f"\n{'No':>3}  {'Type':32} {'Name':38} {'Issues':40} Status")
    for r in rows:
        print(f"{r['no']:>3}  {r['type'][:32]:32} {r['name'][:38]:38} {r['identity_issues'][:40]:40} {r['status_hint']}")


# ------------------------------------------------------------------ conversion
def ref(kind, var):
    env = VARS[var][0]
    return {"bundle": f"${{var.{var}}}", "jobjson": f"__{env}__", "pipeline": f"$({env})",
            "adf": f"@{{pipeline().globalParameters.{var}}}"}[kind]


def rewrite_text(text, kind):
    log, cnt = [], {"run_as": 0, "perm": 0, "email": 0, "sp": 0, "skipped": 0}

    def sub(pattern, repl, value_group, counter):
        def f(m):
            if allowed(m.group(value_group)):
                cnt[counter] += 1
                return m.expand(repl)
            cnt["skipped"] += 1
            return m.group(0)
        return re.sub(pattern, f, text)

    if kind in ("bundle", "jobjson"):
        mi, grp = ref(kind, "mi_application_id"), ref(kind, "dbx_access_group")
        text = sub(r'("run_as"\s*:\s*\{\s*)"(?:user_name|service_principal_name)"\s*:\s*"([^"$_][^"]*)"',
                   rf'\1"service_principal_name": "{mi}"', 2, "run_as")
        text = sub(r'(run_as:\s*\n\s+)(?:user_name|service_principal_name):\s*([^\s$_]\S*)',
                   rf'\1service_principal_name: {mi}', 2, "run_as")
        text = sub(r'"user_name"\s*:\s*"([^"]*@[^"]*)"', f'"group_name": "{grp}"', 1, "perm")
        text = sub(r'\buser_name:\s*(\S+@\S+)', f'group_name: {grp}', 1, "perm")
        text = sub(r'(\bservice_principal_name:\s*)(' + GUID + ')', rf'\1{mi}', 2, "sp")
        text = sub(r'("service_principal_name"\s*:\s*")(' + GUID + ')', rf'\1{mi}', 2, "sp")
    if kind == "pipeline":
        text = sub(r'((?:ARM_CLIENT_ID|AZURE_CLIENT_ID|servicePrincipalId|client[_-]?id)["\'\s:=]+["\']?)(' + GUID + ')',
                   rf'\1{ref(kind, "mi_application_id")}', 2, "sp")
    text = sub(r'(' + EMAIL_SUB_RE.pattern + ')', ref(kind, "notification_group"), 1, "email")
    if cnt["run_as"]: log.append("run_as -> managed identity variable")
    if cnt["perm"]: log.append(f"{cnt['perm']} user permission(s) -> access group variable")
    if cnt["sp"]: log.append(f"{cnt['sp']} service principal ID(s) -> managed identity variable")
    if cnt["email"]: log.append(f"{cnt['email']} email(s) -> notification group variable")
    if cnt["skipped"]: log.append(f"{cnt['skipped']} excluded identity occurrence(s) left unchanged")
    return text, log


# ------------------------------------------------------------------ Jobs API payloads + validation
def clean_job(d):
    """Take a jobs/get response, an exported job, or plain settings -> (JobSettings, ACL, notes).
    Drops read-only fields so the result is a valid reset/create payload."""
    notes = []
    s = dict(d.get("settings", d))
    acl = s.pop("access_control_list", None) or d.get("access_control_list") or []
    for k in list(s):
        if k in READ_ONLY_FIELDS:
            s.pop(k); notes.append(f"removed read-only '{k}'")
    if s.get("format"):
        s.pop("format"); notes.append("removed deprecated 'format'")
    return s, acl, notes


def convert_settings(s, acl):
    """Dict-level conversion of JobSettings to managed identity / groups (JSON jobs)."""
    log, mi = [], ref("jobjson", "mi_application_id")
    grp, notif = ref("jobjson", "dbx_access_group"), ref("jobjson", "notification_group")
    ra = s.get("run_as") or {}
    who = ra.get("user_name") or ra.get("service_principal_name")
    if not ra or (who and not who.startswith("__") and allowed(who)):
        s["run_as"] = {"service_principal_name": mi}
        log.append("run_as -> managed identity variable" + ("" if ra else " (was creator by default)"))
    elif who and not allowed(who):
        log.append("run_as identity excluded - left unchanged")

    def fix_emails(en, where):
        n = 0
        for k in [k for k in en if k != "no_alert_for_skipped_runs"]:
            if isinstance(en[k], list):
                old = en[k]
                conv = [x for x in old if EMAIL_RE.fullmatch(str(x)) and allowed(str(x))]
                keep = [x for x in old if x not in conv]
                en[k] = keep + ([notif] if conv and notif not in keep else [])
                n += len(conv)
        if n: log.append(f"{n} email(s) in {where} -> notification group variable")

    if isinstance(s.get("email_notifications"), dict):
        fix_emails(s["email_notifications"], "job notifications")
    for t in s.get("tasks", []) or []:
        if isinstance(t.get("email_notifications"), dict):
            fix_emails(t["email_notifications"], f"task {t.get('task_key')}")
    new_acl, seen = [], set()
    for e in acl:
        e = {k: v for k, v in e.items() if k in ACL_PRINCIPALS | {"permission_level"}}
        principal = e.get("user_name") or e.get("service_principal_name")
        if principal and not principal.startswith("__") and not allowed(principal):
            log.append("excluded identity permission left unchanged")
        elif "service_principal_name" in e and re.fullmatch(GUID, e["service_principal_name"]):
            e = {"service_principal_name": mi, "permission_level": e.get("permission_level", "CAN_VIEW")}
            log.append("service principal permission -> managed identity")
        elif "user_name" in e and e.get("permission_level") != "IS_OWNER":
            e = {"group_name": grp, "permission_level": e.get("permission_level", "CAN_VIEW")}
            log.append("user permission -> access group variable")
        elif "user_name" in e and e.get("permission_level") == "IS_OWNER":
            e = {"service_principal_name": mi, "permission_level": "IS_OWNER"}
            log.append("owner person -> managed identity")
        key = json.dumps(e, sort_keys=True)
        if key not in seen:
            seen.add(key); new_acl.append(e)
    return s, new_acl, log


def validate_job(s, acl, label):
    """Structural checks against the Jobs API 2.2 JobSettings schema. Returns list of errors."""
    err = []
    unknown = set(s) - JOB_SETTINGS_FIELDS
    if unknown: err.append(f"unknown field(s) not in Jobs API: {sorted(unknown)}")
    if not s.get("name"): err.append("missing 'name'")
    tasks = s.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        err.append("'tasks' must be a non-empty list")
    else:
        keys = [t.get("task_key") for t in tasks]
        if None in keys: err.append("every task needs 'task_key'")
        if len(set(keys)) != len(keys): err.append("duplicate task_key")
        for t in tasks:
            for dep in t.get("depends_on", []) or []:
                if dep.get("task_key") not in keys:
                    err.append(f"task {t.get('task_key')} depends on unknown task {dep.get('task_key')}")
    ra = s.get("run_as")
    if ra is not None:
        if not isinstance(ra, dict) or len(set(ra) & RUN_AS_FIELDS) != 1 or set(ra) - RUN_AS_FIELDS:
            err.append("run_as must have exactly one of user_name / service_principal_name / group_name")
        elif "user_name" in ra and allowed(ra["user_name"]):
            err.append("run_as is still a person")
    en = s.get("email_notifications")
    if en is not None:
        if not isinstance(en, dict) or set(en) - EMAIL_NOTIFY_FIELDS:
            err.append(f"email_notifications has invalid fields: {sorted(set(en) - EMAIL_NOTIFY_FIELDS) if isinstance(en, dict) else en}")
        else:
            for k, v in en.items():
                if k != "no_alert_for_skipped_runs" and not isinstance(v, list):
                    err.append(f"email_notifications.{k} must be a list")
                elif k != "no_alert_for_skipped_runs" and any(EMAIL_RE.fullmatch(str(x)) and allowed(str(x)) for x in v):
                    err.append(f"email_notifications.{k} still has a personal email")
    if sum(1 for k in ("schedule", "trigger", "continuous") if s.get(k)) > 1:
        err.append("only one of schedule / trigger / continuous may be set")
    if s.get("triggers") and any(s.get(k) for k in ("schedule", "trigger", "continuous")):
        err.append("'triggers' cannot be combined with schedule / trigger / continuous")
    owners = 0
    for e in acl:
        if len(set(e) & ACL_PRINCIPALS) != 1: err.append(f"ACL entry needs exactly one principal: {e}")
        if e.get("permission_level") not in ACL_LEVELS: err.append(f"ACL invalid permission_level: {e}")
        if "user_name" in e and allowed(e["user_name"]): err.append("ACL still grants a person")
        owners += e.get("permission_level") == "IS_OWNER"
    if owners > 1: err.append("more than one IS_OWNER")
    return [f"{label}: {x}" for x in err]


def bundle_job_dict(path, key):
    """Parse one job out of a bundle YAML (needs PyYAML) and map bundle permissions to ACL form."""
    try:
        import yaml
    except ImportError:
        return None
    d = yaml.safe_load(Path(path).read_text()) or {}
    job = dict(((d.get("resources") or {}).get("jobs") or {}).get(key) or {})
    perms = job.pop("permissions", []) or []
    acl = [{**{k: v for k, v in p.items() if k in ACL_PRINCIPALS},
            "permission_level": p.get("level")} for p in perms]
    job.setdefault("name", key)
    return job, acl


# ------------------------------------------------------------------ live workspace version
def ws_get_job(host, job_id):
    d = dbx_get(host, "/api/2.2/jobs/get", {"job_id": job_id})
    p = dbx_get(host, f"/api/2.0/permissions/jobs/{job_id}", check=False) or {}
    acl = []
    for e in p.get("access_control_list", []):
        for x in [x for x in e.get("all_permissions", []) if not x.get("inherited")]:
            acl.append({**{k: e[k] for k in ACL_PRINCIPALS if k in e}, "permission_level": x["permission_level"]})
    d["access_control_list"] = acl
    return d


# One deterministic converter per object type. Each takes (root, item, ctx) with
# ctx = dict(host, ws, payload_dir, errors), edits the file in place and returns its change log lines.
# Used by cmd_convert (CLI/UI) and by the LangChain tools in tools.py - the only code that changes files.
def item_path(root, item):
    return Path(root, item["id"].partition(":")[2].split("#")[0])


def export_workspace_job(root, item, ctx):
    """Workspace-only job -> databricks/jobs/<name>.json in the repo. Returns (JSON job item, log)."""
    job_id = item["id"].partition(":")[2]
    rel = f"databricks/jobs/{re.sub(r'[^A-Za-z0-9_-]+', '_', item['name']).strip('_')}.json"
    Path(root, rel).parent.mkdir(parents=True, exist_ok=True)
    Path(root, rel).write_text(json.dumps(ws_get_job(ctx["host"], int(job_id)), indent=2))
    return ({**item, "id": f"DBX_JOB_JSON:{rel}", "file": rel, "exported": True},
            [f"exported live job {job_id} from workspace into repo"])


def convert_bundle_job(root, item, ctx):
    """Databricks bundle job (YAML): run_as / permissions / SP IDs / emails -> ${var.*} references."""
    key = item["id"].partition("#")[2]
    path = item_path(root, item)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    s, e = yaml_job_blocks(lines)[key]
    blk, log = rewrite_text("".join(lines[s:e]), "bundle")
    path.write_text("".join(lines[:s]) + blk + "".join(lines[e:]), encoding="utf-8")
    parsed = bundle_job_dict(path, key)
    if parsed:
        ctx["errors"] += validate_job(*parsed, item["name"])
        log.append("validated against Jobs API schema")
    else:
        log.append("bundle not schema-checked (install PyYAML); run 'databricks bundle validate' in CI")
    return log


def convert_job_json(root, item, ctx):
    """Standalone job JSON: live workspace version if any, read-only fields dropped, identities -> __TOKENS__,
    Jobs API 2.2 validation, and reset/create/permissions payloads written outside the repo."""
    path, log = item_path(root, item), []
    d = json.loads(path.read_text(encoding="utf-8"))
    live = None if item.get("exported") else (ctx["ws"] or {}).get(item["name"])
    if live:
        d = ws_get_job(ctx["host"], live["job_id"])
        log.append(f"took current workspace version (job {live['job_id']}) instead of repo copy")
    job_id = d.get("job_id") or (live or {}).get("job_id")
    s, acl, notes = clean_job(d)
    log += notes
    s, acl, l2 = convert_settings(s, acl)
    log += l2
    ctx["errors"] += validate_job(s, acl, item["name"])
    # Repo file = create-style payload (settings + access_control_list), no read-only fields
    path.write_text(json.dumps({**s, **({"access_control_list": acl} if acl else {})}, indent=2) + "\n", encoding="utf-8")
    # Ready-to-use API payloads (variable tokens, no real values) written OUTSIDE the repo
    base = Path(ctx["payload_dir"], path.stem); base.parent.mkdir(parents=True, exist_ok=True)
    if job_id:
        Path(f"{base}.reset.json").write_text(json.dumps({"job_id": job_id, "new_settings": s}, indent=2))
    Path(f"{base}.create.json").write_text(json.dumps({**s, "access_control_list": acl}, indent=2))
    if acl:
        Path(f"{base}.permissions.json").write_text(json.dumps({"access_control_list": acl}, indent=2))
    log.append("validated against Jobs API 2.2 schema; payloads prepared")
    return log


def convert_ci_pipeline(root, item, ctx):
    """Azure DevOps pipeline YAML: SP client IDs -> $(MI_APPLICATION_ID), emails -> $(NOTIFICATION_GROUP)."""
    path = item_path(root, item)
    text, log = rewrite_text(path.read_text(encoding="utf-8"), "pipeline")
    path.write_text(text, encoding="utf-8")
    return log


def convert_adf_pipeline(root, item, ctx):
    """ADF pipeline: hardcoded emails -> global parameter notification_group."""
    path = item_path(root, item)
    text, n = EMAIL_SUB_RE.subn(lambda m: ref("adf", "notification_group") if allowed(m.group(0)) else m.group(0),
                                path.read_text(encoding="utf-8"))
    path.write_text(text, encoding="utf-8")
    return [f"{n} email(s) -> ADF global parameter notification_group"] if n else []


def convert_adf_linked_service(root, item, ctx):
    """ADF Databricks linked service: access token -> authentication MSI (needs workspaceResourceId)."""
    path = item_path(root, item)
    d = json.loads(path.read_text(encoding="utf-8")); tp = d["properties"]["typeProperties"]
    if tp.get("authentication") == "MSI" or tp.get("credential"):
        return ["already managed identity"]
    if not tp.get("workspaceResourceId"):
        return ["MANUAL: needs workspaceResourceId before switching to MSI"]
    tp.pop("accessToken", None); tp["authentication"] = "MSI"
    path.write_text(json.dumps(d, indent=4) + "\n", encoding="utf-8")
    return ["token auth -> ADF managed identity (MSI); grant ADF identity access in Databricks"]


CONVERTERS = {
    "DBX_BUNDLE_JOB": convert_bundle_job,
    "DBX_JOB_JSON": convert_job_json,
    "CI_PIPELINE": convert_ci_pipeline,
    "ADF_PIPELINE": convert_adf_pipeline,
    "ADF_LINKED_SERVICE": convert_adf_linked_service,
}


def convert_item(root, item, ctx):
    """Convert one selected object with the converter for its type. Returns [(file, object, change)]."""
    log = []
    if item["id"].startswith("WORKSPACE_ONLY:"):   # export the live job into the repo, then treat it as a JSON job
        item, log = export_workspace_job(root, item, ctx)
    log += CONVERTERS[item["id"].partition(":")[0]](root, item, ctx)
    return [(item["file"], item["name"], l) for l in log] or [(item["file"], item["name"], "nothing to change")]


def validate_converted(root, items):
    """Re-check converted Databricks jobs from the files on disk (Jobs API 2.2). Returns errors."""
    errors = []
    for it in items:
        kind, path = it["id"].partition(":")[0], item_path(root, it)
        if kind == "DBX_BUNDLE_JOB":
            parsed = bundle_job_dict(path, it["id"].partition("#")[2])
            errors += validate_job(*parsed, it["name"]) if parsed else []
        elif kind == "DBX_JOB_JSON":
            errors += validate_job(*clean_job(json.loads(path.read_text(encoding="utf-8")))[:2], it["name"])
    return errors


def find_leaks(root, values):
    """Compliance guard: files under root that contain any entered identity value (paths only, never values)."""
    vals = [v for v in (values or {}).values() if v]
    if not vals or not Path(root).exists():
        return []
    return [str(p.relative_to(root)) for p in Path(root).rglob("*")
            if ".git" not in p.parts and p.is_file() and any(v in p.read_text(encoding="utf-8", errors="ignore") for v in vals)]


# Fixed, reviewed steps for findings that are never changed automatically. Shown by the CLI/UI and returned
# by the manual_guidance tool, so no model ever writes these fixes. Last field: does it keep the object from
# counting as completed (a service connection can't be checked from the repo, so it doesn't).
MANUAL_PLAYBOOK = [
    (USER_PATH_RE, "Code in a personal /Users/<email>/ folder",
     "Not rewritten automatically: the job breaks if the new path doesn't exist yet. Move the notebook/file to "
     "/Workspace/Shared/... or a Git folder, update the task's notebook_path / python_file, then convert again.", True),
    (re.compile(r"fs\.azure\.account\.oauth2", re.I), "Spark OAuth settings with a service principal",
     "Remove the fs.azure.account.oauth2.* keys from spark_conf / code. Create a Unity Catalog storage credential "
     "backed by an Access Connector (managed identity) and an external location for the storage path; grant "
     "READ FILES / WRITE FILES to the access group.", True),
    (re.compile(r"dapi[0-9a-f]{32}", re.I), "Databricks personal access token in code",
     "Delete it from the code and revoke it (User Settings > Developer > Access tokens). Use the managed "
     "identity instead (OAuth / Databricks CLI profile; ADF linked service with MSI).", True),
    (re.compile(r"client[_-]?secret|ARM_CLIENT_SECRET|AZURE_CLIENT_SECRET|servicePrincipalKey", re.I),
     "Service principal secret",
     "Remove it. Azure DevOps: use a workload identity federation service connection. Databricks: the managed "
     "identity. After cutover delete the secret from Key Vault and the app registration.", True),
    (re.compile(r"azureSubscription|connectedServiceName"), "Azure DevOps service connection",
     "Convert it to workload identity federation: Project settings > Service connections > the connection > "
     "Convert. No pipeline change needed.", False),
]
ADF_LS_NO_RESOURCE = ("ADF linked service without workspaceResourceId",
                      "Add typeProperties.workspaceResourceId (the Databricks workspace's Azure resource ID), give the "
                      "ADF managed identity Contributor on the workspace, then convert the linked service again.")


def manual_guidance(text, item_type="", blocking_only=False):
    """[(finding, steps)] for manual items in this object's text."""
    out = [(title, steps) for rx, title, steps, blocks in MANUAL_PLAYBOOK
           if rx.search(text) and (blocks or not blocking_only)]
    if item_type.startswith("ADF Databricks linked") and "workspaceResourceId" not in text \
            and '"MSI"' not in text and '"credential"' not in text:
        out.append(ADF_LS_NO_RESOURCE)
    return out


# ------------------------------------------------------------------ status (read-only, for tracking)
MI_MARKERS = re.compile(r"\$\{var\.(?:mi_application_id|notification_group|dbx_access_group)\}|"
                        r"__(?:MI_APPLICATION_ID|NOTIFICATION_GROUP|DBX_ACCESS_GROUP)__|"
                        r"\$\((?:MI_APPLICATION_ID|NOTIFICATION_GROUP|DBX_ACCESS_GROUP)\)|"
                        r"globalParameters\.notification_group|\"authentication\"\s*:\s*\"MSI\"|\"credential\"\s*:\s*\{")


def object_text(root, item):
    """The object's text in the repo (only its job block for a bundle job)."""
    text = item_path(root, item).read_text(encoding="utf-8", errors="ignore")
    if item["id"].startswith("DBX_BUNDLE_JOB:"):
        lines = text.splitlines(keepends=True)
        s, e = yaml_job_blocks(lines)[item["id"].partition("#")[2]]
        text = "".join(lines[s:e])
    return text


def _acl_core(acl):
    return [{k: v for k, v in e.items() if k in ACL_PRINCIPALS | {"permission_level"}} for e in acl]


def pending_changes(root, item, text=None):
    """What converting this object would still change, without changing anything. Honours the identity
    filter (ALLOWED), so excluded identities never count as pending. [] = nothing left to convert."""
    kind = item["id"].partition(":")[0]
    text = object_text(root, item) if text is None else text
    keep = lambda log: [x for x in log if "excluded" not in x]   # noqa: E731
    if kind in ("DBX_BUNDLE_JOB", "CI_PIPELINE"):
        new, log = rewrite_text(text, "bundle" if kind == "DBX_BUNDLE_JOB" else "pipeline")
        return keep(log) if new != text else []
    if kind == "ADF_PIPELINE":
        n = sum(1 for m in EMAIL_SUB_RE.finditer(text) if allowed(m.group(0)))
        return [f"{n} email(s) -> ADF global parameter notification_group"] if n else []
    if kind == "ADF_LINKED_SERVICE":
        tp = json.loads(text)["properties"]["typeProperties"]
        if tp.get("authentication") == "MSI" or tp.get("credential"):
            return []
        return ["token auth -> ADF managed identity (MSI)" if tp.get("workspaceResourceId")
                else "MANUAL: needs workspaceResourceId before switching to MSI"]
    if kind == "DBX_JOB_JSON":
        import copy
        s, acl, _ = clean_job(json.loads(text))
        before = json.dumps([s, _acl_core(acl)], sort_keys=True)
        s2, acl2, log = convert_settings(copy.deepcopy(s), copy.deepcopy(acl))
        return keep(log) if json.dumps([s2, acl2], sort_keys=True) != before else []
    return []


DEPLOY_TEMPLATE = "pipelines/templates/databricks-deploy-mi.yml"   # added by scaffold(), not a migration target


def object_status(root, item):
    """Pending (the converter would still change it) > Manual (only blocking manual work left) >
    Completed (converted: variable references in place) > Not impacted (never had identities)."""
    if Path(item["file"]).as_posix() == DEPLOY_TEMPLATE:   # the tool's own template must not count as progress
        return dict(status="Not impacted", todo=[], manual=[])
    text = object_text(root, item)
    todo = [x for x in pending_changes(root, item, text) if not x.startswith("MANUAL")]
    manual = [title for title, _ in manual_guidance(text, item["type"], blocking_only=True)]
    status = ("Pending" if todo else "Manual" if manual else
              "Completed" if MI_MARKERS.search(text) else "Not impacted")
    return dict(status=status, todo=todo, manual=manual)


BUNDLE_VAR_DECL = "".join(f"  {v}:\n    description: {lbl} (secret, set from ADO variable group)\n"
                          for v, (_, lbl) in VARS.items())

PIPELINE_TEMPLATE = """# Generated by ado_mi_scanner.py. Deploys Databricks workflows with the managed identity.
# Values come ONLY from the secret variable group; nothing sensitive is stored in this repo.
# ADF: set global parameters at deploy time with ARM overrides, e.g.
#   -<factory>_properties_globalParameters_notification_group_value "$(NOTIFICATION_GROUP)"
parameters:
  - name: variableGroup
    type: string
  - name: serviceConnection   # workload identity federation, no client secret
    type: string

jobs:
  - job: deploy_databricks
    variables:
      - group: ${{ parameters.variableGroup }}
    steps:
      - checkout: self
      - task: AzureCLI@2
        displayName: Deploy Databricks workflows (managed identity)
        inputs:
          azureSubscription: ${{ parameters.serviceConnection }}
          scriptType: bash
          scriptLocation: inlineScript
          inlineScript: |
            set -euo pipefail
            # Standalone job JSON: fill __TOKENS__ in the agent's temporary copy only
            python3 - <<'PY'
            import os, pathlib, re
            for p in pathlib.Path('.').rglob('*.json'):
                t = p.read_text()
                n = re.sub(r'__([A-Z_]+)__', lambda m: os.environ.get(m.group(1), m.group(0)), t)
                if n != t: p.write_text(n)
            PY
            if [ -f databricks.yml ]; then databricks bundle deploy; fi
        env:   # secret variables must be mapped explicitly; they are masked in logs
""" + "".join(f"          {e}: $({e})\n          BUNDLE_VAR_{v}: $({e})\n" for v, (e, _) in VARS.items())


def scaffold(root, selected):
    out = []
    kinds = {i["id"].split(":")[0] for i in selected}
    bundle = Path(root, "databricks.yml")
    if "DBX_BUNDLE_JOB" in kinds and bundle.exists():
        t = bundle.read_text()
        missing = [v for v in VARS if not re.search(rf"^\s+{v}\s*:", t, re.M)]
        if missing:
            decl = "".join(f"  {v}:\n    description: {VARS[v][1]} (secret, set from ADO variable group)\n" for v in missing)
            if re.search(r"^variables\s*:", t, re.M):
                t = re.sub(r"^variables\s*:\s*\n", "variables:\n" + decl, t, count=1, flags=re.M)
            else:
                t = t.rstrip() + "\n\nvariables:\n" + decl
            bundle.write_text(t); out.append(("databricks.yml", "-", "declared variables (no values)"))
    if "ADF_PIPELINE" in kinds:
        for f in Path(root).rglob("*.json"):
            if ".git" in f.parts: continue
            try: d = json.loads(f.read_text())
            except ValueError: continue
            if isinstance(d, dict) and "globalParameters" in d.get("properties", {}) or \
               (isinstance(d, dict) and str(d.get("type", "")).endswith("factories")):
                gp = d.setdefault("properties", {}).setdefault("globalParameters", {})
                if "notification_group" not in gp:
                    gp["notification_group"] = {"type": "String", "value": ""}
                    f.write_text(json.dumps(d, indent=4) + "\n")
                    out.append((str(f.relative_to(root)), "-", "added empty ADF global parameter notification_group"))
                break
    tpl = Path(root, DEPLOY_TEMPLATE)
    tpl.parent.mkdir(parents=True, exist_ok=True); tpl.write_text(PIPELINE_TEMPLATE)
    out.append((str(tpl.relative_to(root)), "-", "CI template mapping secret variables"))
    return out


def secret_value(env):
    """Inside Databricks: read identity values from a Key Vault-backed secret scope (SP2MI_VALUES_SCOPE),
    keys mi-application-id / notification-group / dbx-access-group. Never printed."""
    scope = os.getenv("SP2MI_VALUES_SCOPE")
    if not (scope and in_databricks_runtime()):
        return None
    try:
        from databricks.sdk.runtime import dbutils
        return dbutils.secrets.get(scope, env.lower().replace("_", "-"))
    except Exception:  # noqa: BLE001 - missing key means "not configured"
        return None


def bundle_validate(dest, chosen):
    """Extra check with 'databricks bundle validate' (local CLI) using dummy values, never real ones."""
    if not (any(i["id"].startswith("DBX_BUNDLE_JOB") for i in chosen) and Path(dest, "databricks.yml").exists()
            and dbx_mode() == "cli" and shutil.which("databricks")):
        return []
    dummy = {"mi_application_id": "00000000-0000-0000-0000-000000000000",
             "notification_group": "placeholder@example.com", "dbx_access_group": "placeholder-group"}
    cmd = ["databricks", "bundle", "validate"] + [f"--var={k}={v}" for k, v in dummy.items()] + \
          (["-p", dbx_profile()] if dbx_profile() else [])
    r = subprocess.run(cmd, cwd=dest, capture_output=True, text=True)
    msg = "databricks bundle validate: OK" if r.returncode == 0 else \
        "WARNING databricks bundle validate: " + (r.stderr or r.stdout).strip().splitlines()[-1][:200]
    return [("databricks.yml", "-", msg)]


def parse_numbers(s):
    nums = set()
    for part in s.replace(" ", "").split(","):
        if "-" in part:
            x, y = part.split("-"); nums.update(range(int(x), int(y) + 1))
        elif part:
            nums.add(int(part))
    return nums


def create_variable_group(org, project, name, values):
    import requests
    h = {"Authorization": f"Bearer {token(ADO_RESOURCE)}", "Content-Type": "application/json"}
    base = f"https://dev.azure.com/{org}"
    proj = requests.get(f"{base}/_apis/projects/{project}?api-version=7.1", headers=h, timeout=30)
    proj.raise_for_status()
    body = {"name": name, "type": "Vsts", "description": "Managed identity migration - secret values",
            "variables": {k: {"value": v, "isSecret": True} for k, v in values.items()},
            "variableGroupProjectReferences": [{"name": name, "projectReference": {"id": proj.json()["id"], "name": project}}]}
    r = requests.post(f"{base}/_apis/distributedtask/variablegroups?api-version=7.1", headers=h, json=body, timeout=30)
    if r.status_code >= 300:
        sys.exit(f"Variable group creation failed ({r.status_code}): {r.text[:300]}")
    print(f"Created secret variable group '{name}'.")


def workspace_only_items(items, ws):
    """Live workspace jobs with no matching object in the repo (convertible by exporting them first)."""
    if ws is None:
        return []
    repo_names = {i["name"] for i in items}
    return [dict(id=f"WORKSPACE_ONLY:{w['job_id']}", type="Databricks workflow (workspace only)",
                 name=n_, file="", iss=["runs as a person"] if "@" in w["run_as"] else [], status_hint="not in repo")
            for n_, w in ws.items()
            if not any(n_ == r or n_.endswith(" " + r) or n_.endswith("]" + r) for r in repo_names)]


def cmd_convert(a):
    global ALLOWED
    dest = os.path.join(a.workdir, a.repo)
    if os.path.exists(dest):
        sys.exit(f"{dest} already exists; remove it or use another --workdir")
    print(f"Cloning {a.repo} @ {a.branch} ...")
    clone(a.org, a.project, a.repo, a.branch, dest)
    items = discover(dest)
    host = (a.databricks_host or default_dbx_host() or "").rstrip("/") or None
    ws = workspace_jobs(host) if host else None
    items += workspace_only_items(items, ws)
    for i, it in enumerate(items, 1):
        it.update(no=i, identity_issues="; ".join(it["iss"]) or "none")

    ALLOWED = None
    if getattr(a, "identities", None):
        n = load_identity_filter(a.identities)
        print(f"Identity filter: {n} identity(ies) excluded - left unchanged in every file")
    elif getattr(a, "allowed_keys", None) is not None:      # from the UI
        ALLOWED = set(a.allowed_keys)
        print(f"Identity filter: {len(a.allowed_keys)} identity(ies) included, the rest left unchanged")
    if getattr(a, "select_ids", None):          # used by the UI: stable IDs, not row numbers
        chosen = [i for i in items if i["id"] in set(a.select_ids)]
    elif a.selection:
        with open(a.selection) as f:
            want = {r["id"] for r in csv.DictReader(f) if r.get("convert", "").strip().upper() in ("Y", "YES")}
        chosen = [i for i in items if i["id"] in want]
        missing = want - {i["id"] for i in chosen}
        if missing: print(f"Warning: {len(missing)} selected item(s) not found on {a.branch}: {sorted(missing)[:5]}")
    else:
        if not a.select:
            print_table(items)
            a.select = input("\nNumbers to convert (e.g. 1,3,5-8): ")
        nums = parse_numbers(a.select)
        chosen = [i for i in items if i["no"] in nums]
    if not chosen:
        sys.exit("Nothing selected.")
    print(f"\nPre-conversion report: {len(chosen)} of {len(items)} objects selected")
    print(f"  with identity changes: {sum(1 for i in chosen if is_candidate(i['identity_issues']))}"
          f"   already compliant: {sum(1 for i in chosen if not is_candidate(i['identity_issues']))}")
    for i in chosen:
        print(f"  {i['no']:>3}  {i['type']}: {i['name']}  [{i['identity_issues']}]  {i.get('status_hint', '')}")
    if not a.yes and input("Proceed? (y/N): ").strip().lower() not in ("y", "yes"):
        sys.exit("Stopped before any change.")

    feature = a.feature_branch or input("Feature branch name [feature/mi-migration]: ").strip() or "feature/mi-migration"
    if not feature.startswith("feature/"): feature = "feature/" + feature
    values = {}
    for v, (env, label) in VARS.items():
        val = os.environ.get(env) or secret_value(env)
        if not val and not getattr(a, "no_values", False):
            val = getpass.getpass(f"{label} (hidden): ").strip()
            if not val: sys.exit(f"{label} is required")
        if val: values[env] = val
    if a.create_variable_group and len(values) < len(VARS):
        sys.exit("--create-variable-group needs all three values")

    start_branch(dest, feature)
    ctx = dict(host=host, ws=ws, payload_dir=a.payload_dir, errors=[])
    log = []
    for it in chosen:
        log += convert_item(dest, it, ctx)
    log += scaffold(dest, chosen)
    log += bundle_validate(dest, chosen)
    if ctx["errors"]:
        print("\nValidation against the Databricks Jobs API failed - nothing committed:")
        for e in ctx["errors"]: print("  -", e)
        sys.exit(1)

    leaks = find_leaks(dest, values) + find_leaks(a.payload_dir, values)   # compliance guard
    if leaks:
        sys.exit(f"ABORT: an entered value was found in {leaks[0]}; nothing committed.")

    commit(dest, f"SP to MI conversion for {len(chosen)} selected object(s)")
    with open(a.out, "w", newline="") as f:
        w = csv.writer(f); w.writerow(["file", "object", "change"]); w.writerows(log)
    if a.create_variable_group:
        create_variable_group(a.org, a.project, a.variable_group, values)

    print(f"\nBase branch: {a.branch}   Feature branch: {feature}   Working copy: {dest}")
    for fl, obj, ch in log: print(f"  {fl}  [{obj}]  {ch}")
    print(f"Change log: {a.out}")
    if a.push:
        push(dest, feature)
        print(f"Pushed '{feature}'. Raise a pull request into '{a.branch}'.")
    else:
        print("Review the working copy, then re-run with --push or push it yourself.")
    return dict(feature=feature, dest=dest, log=log, chosen=chosen)


# sp2mi <command> forwards these to the other entry points, so one name covers everything.
FORWARD = {  # command: (module, function, help)
    "demo": ("sp_to_mi.launch", "demo", "start the UI with sample data, no Azure needed"),
    "ui": ("sp_to_mi.launch", "ui", "start the UI at http://localhost:8501"),
    "access": ("sp_to_mi.access", "main", "check prerequisites: installation, sign-ins, access"),
    "agent": ("sp_to_mi.tools", "main", "AI agent that only calls the conversion tools (needs an AI extra)"),
}


def main():
    argv = sys.argv[1:]
    if argv and argv[0] in FORWARD:
        import importlib
        mod, fn, _ = FORWARD[argv[0]]
        try:
            target = getattr(importlib.import_module(mod), fn)
        except ImportError:   # e.g. the copy of this file in the skill folder
            sys.exit(f"'{argv[0]}' needs the sp2mi project: uv run sp2mi {argv[0]}")
        sys.argv = [f"sp2mi {argv[0]}"] + argv[1:]
        return target()
    ap = argparse.ArgumentParser(prog="sp2mi", description="SP to MI conversion. Add --help after a command "
                                 "for its options, e.g. uv run sp2mi inventory --help")
    sub = ap.add_subparsers(dest="cmd", title="commands", metavar="<command>")
    for name in ("demo", "ui", "access"):
        sub.add_parser(name, help=FORWARD[name][2], add_help=False)
    sub.add_parser("inventory", help="scan the production branch (+ workspace), write inventory.csv and the report")
    sub.add_parser("convert", help="convert the selected objects on a feature branch")
    sub.add_parser("agent", help=FORWARD["agent"][2], add_help=False)
    for name in ("inventory", "convert"):
        s = sub.choices[name]
        s.add_argument("--org", required=True); s.add_argument("--project", required=True)
        s.add_argument("--repo", required=True)
        s.add_argument("--branch", required=True, help="Production branch to start from (main, develop, ...)")
    inv = sub.choices["inventory"]
    inv.add_argument("--databricks-host", help="Compare with live workspace jobs (Entra ID sign-in)")
    inv.add_argument("--out", default="inventory.csv")
    inv.add_argument("--report", default="inventory_report.md")
    cv = sub.choices["convert"]
    cv.add_argument("--selection", help="inventory.csv with Y in the 'convert' column")
    cv.add_argument("--identities", help="identities.csv from inventory; convert=N excludes that identity everywhere")
    cv.add_argument("--select", help="Numbers from the list, e.g. 1,3,5-8")
    cv.add_argument("--feature-branch"); cv.add_argument("--workdir", default="./work")
    cv.add_argument("--variable-group", default="dbx-managed-identity")
    cv.add_argument("--create-variable-group", action="store_true")
    cv.add_argument("--push", action="store_true"); cv.add_argument("--out", default="change_log.csv")
    cv.add_argument("--databricks-host", help="Use the live workspace version of each job (Entra ID sign-in)")
    cv.add_argument("--payload-dir", default="./payloads", help="Jobs API payloads (outside the repo)")
    cv.add_argument("--yes", action="store_true", help="Skip the proceed prompt")
    cv.add_argument("--no-values", action="store_true",
                    help="Unattended run: identity values not needed (code only gets variable references)")
    a = ap.parse_args()
    if not a.cmd:   # plain `uv run sp2mi`: show what it can do instead of an error
        ap.print_help()
        return
    cmd_inventory(a) if a.cmd == "inventory" else cmd_convert(a)


if __name__ == "__main__":
    main()
