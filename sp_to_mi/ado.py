"""
Azure DevOps REST for the guided flow: repos, branches, the repo's existing pipelines, runs with their
stages, and pull requests. Signs in with your Entra ID (core.token); no PATs.

Guard rails, whatever the caller asks:
- pipelines are only run on feature/ branches (they deploy to dev); prod deploys after the PR is merged
- pull requests only go from a feature/ branch into another branch
- nothing here takes or sends identity values; PR text is redacted
"""
from urllib.parse import quote

try:
    from sp_to_mi import core
except ImportError:  # inside the skill folder
    import core


class AdoError(RuntimeError):
    pass


def _call(method, org, project, path, params=None, body=None):
    """One Azure DevOps REST call -> JSON. Replaced by a local router in demo mode."""
    import requests
    url = f"https://dev.azure.com/{quote(org)}/{quote(project)}/_apis/{path}"
    r = requests.request(method, url, params={**(params or {}), "api-version": "7.1"}, json=body, timeout=60,
                         headers={"Authorization": f"Bearer {core.token(core.ADO_RESOURCE)}"})
    if r.status_code >= 300:
        raise AdoError(f"Azure DevOps {method} {path.split('?')[0]} failed ({r.status_code}): {r.text[:200]}")
    return r.json() if r.content else {}


def _repo(repo):
    return f"git/repositories/{quote(repo)}"


def _feature_only(branch, what):
    if not str(branch).startswith("feature/"):
        raise AdoError(f"{what} only from a feature/ branch, not '{branch}'. Production deploys after the PR is merged.")


def web_url(org, project, repo=None, suffix=""):
    base = f"https://dev.azure.com/{quote(org)}/{quote(project)}"
    return f"{base}/_git/{quote(repo)}{suffix}" if repo else base + suffix


# ------------------------------------------------------------------ repos and branches
def list_repos(org, project):
    return sorted(r["name"] for r in _call("GET", org, project, "git/repositories").get("value", []))


def list_branches(org, project, repo):
    refs = _call("GET", org, project, f"{_repo(repo)}/refs", {"filter": "heads/"}).get("value", [])
    return sorted(r["name"].removeprefix("refs/heads/") for r in refs)


def repo_id(org, project, repo):
    return _call("GET", org, project, _repo(repo))["id"]


# ------------------------------------------------------------------ the repo's existing pipelines
def pipelines(org, project, repo):
    """Pipeline definitions that build this repo: [{id, name, folder}]."""
    defs = _call("GET", org, project, "build/definitions",
                 {"repositoryId": repo_id(org, project, repo), "repositoryType": "TfsGit"}).get("value", [])
    return [dict(id=d["id"], name=d["name"], folder=d.get("path", "\\")) for d in defs]


def run_pipeline(org, project, pipeline_id, branch):
    """Queue a run of an existing pipeline on a feature branch. Returns {id, name, state, url}."""
    _feature_only(branch, "Pipelines are run")
    r = _call("POST", org, project, f"pipelines/{int(pipeline_id)}/runs",
              body={"resources": {"repositories": {"self": {"refName": f"refs/heads/{branch}"}}}})
    return dict(id=r["id"], name=r.get("name", ""), state=r.get("state", ""),
                url=((r.get("_links") or {}).get("web") or {}).get("href", ""))


def stages(org, project, build_id):
    recs = _call("GET", org, project, f"build/builds/{int(build_id)}/timeline").get("records", []) or []
    return [dict(name=x["name"], state=x.get("state", ""), result=x.get("result") or "")
            for x in sorted((x for x in recs if x.get("type") == "Stage"), key=lambda x: x.get("order", 0))]


def branch_runs(org, project, repo, branch, top=20):
    """Runs on this branch (queued by the tool or triggered by the push), newest first, with stages."""
    builds = _call("GET", org, project, "build/builds", {
        "branchName": f"refs/heads/{branch}", "repositoryId": repo_id(org, project, repo),
        "repositoryType": "TfsGit", "queryOrder": "queueTimeDescending", "$top": top}).get("value", [])
    return [dict(id=b["id"], pipeline=(b.get("definition") or {}).get("name", ""), number=b.get("buildNumber", ""),
                 status=b.get("status", ""), result=b.get("result") or "",
                 url=((b.get("_links") or {}).get("web") or {}).get("href", ""),
                 stages=stages(org, project, b["id"])) for b in builds]


def run_state(run):
    """One word for a run: running / succeeded / failed / canceled / partial."""
    if run["status"] != "completed":
        return "running"
    return {"succeeded": "succeeded", "failed": "failed", "canceled": "canceled",
            "partiallySucceeded": "partial"}.get(run["result"], run["result"] or "completed")


# ------------------------------------------------------------------ pull requests
def active_prs(org, project, repo, target):
    prs = _call("GET", org, project, f"{_repo(repo)}/pullrequests",
                {"searchCriteria.status": "active", "searchCriteria.targetRefName": f"refs/heads/{target}"}).get("value", [])
    return [dict(id=p["pullRequestId"], source=p["sourceRefName"].removeprefix("refs/heads/"), title=p.get("title", ""),
                 url=web_url(org, project, repo, f"/pullrequest/{p['pullRequestId']}")) for p in prs]


def create_pr(org, project, repo, source, target, title, description=""):
    """Open a PR from the feature branch into the production branch (or return the open one)."""
    _feature_only(source, "Pull requests are opened")
    if source == target:
        raise AdoError("Source and target branch are the same.")
    for p in active_prs(org, project, repo, target):
        if p["source"] == source:
            return {**p, "existing": True}
    from sp_to_mi.tools import redact
    p = _call("POST", org, project, f"{_repo(repo)}/pullrequests", body={
        "sourceRefName": f"refs/heads/{source}", "targetRefName": f"refs/heads/{target}",
        "title": redact(title)[:400], "description": redact(description)[:3900]})
    return dict(id=p["pullRequestId"], source=source, title=title, existing=False,
                url=web_url(org, project, repo, f"/pullrequest/{p['pullRequestId']}"))
