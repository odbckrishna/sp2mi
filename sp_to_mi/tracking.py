"""
Migration tracking for the Management page: every object in a repo that is in scope for SP to MI,
with its status and how much is still pending. Read-only: clones into a temp folder, changes nothing.

Status of each object, on the production branch:
  Completed   converted: variable references in place, nothing left for the converter
  In review   still pending on the production branch, but converted on an open PR (feature/ branch)
  Pending     the converter would still change it (service principal, person or email left)
  Manual      only manual work left (personal /Users folder, SP secret, PAT, Spark OAuth, ...)
Objects that never had an identity are "not impacted" and left out of the percentages.
"""
import os, tempfile

from sp_to_mi import ado, core

STATUSES = ("Completed", "In review", "Pending", "Manual")
RANK = {"Pending": 0, "Manual": 1, "Completed": 2, "Not impacted": 2}
MAX_PRS = 10


def _scan(org, project, repo, branch, dest, allowed):
    core.clone(org, project, repo, branch, dest)
    out = {}
    for it in core.discover(dest):
        with core.identity_filter(allowed):
            st = core.object_status(dest, it)
        out[it["id"]] = dict(repo=repo, id=it["id"], name=it["name"], type=it["type"], file=it["file"],
                             hint=it["status_hint"], status=st["status"],
                             left="; ".join(st["todo"] + [f"MANUAL: {m}" for m in st["manual"]]), pr="", pr_url="")
    return out


def summarise(rows):
    """Counts per status and the percentages over impacted objects."""
    counts = {s: sum(r["status"] == s for r in rows) for s in STATUSES}
    total = sum(counts.values())
    done = round(100 * counts["Completed"] / total, 1) if total else 100.0
    return dict(impacted=total, **counts, pct_complete=done, pct_pending=round(100 - done, 1) if total else 0.0)


def repo_status(org, project, repo, branch, allowed=None, with_prs=True):
    """Status of every impacted object in one repo. allowed: identity keys to convert (None = all)."""
    notes = []
    with tempfile.TemporaryDirectory() as tmp:
        try:
            rows = _scan(org, project, repo, branch, os.path.join(tmp, "prod"), allowed)
        except SystemExit as e:   # clone failed (no access, wrong branch)
            raise ado.AdoError(str(e)) from None
        prs = []
        if with_prs:
            try:
                prs = [p for p in ado.active_prs(org, project, repo, branch) if p["source"].startswith("feature/")]
            except Exception as e:  # noqa: BLE001 - PR status is a bonus; still show the rest
                notes.append(f"open pull requests not checked: {e}")
        for i, pr in enumerate(prs[:MAX_PRS]):
            try:
                on_pr = _scan(org, project, repo, pr["source"], os.path.join(tmp, f"pr{i}"), allowed)
            except SystemExit as e:
                notes.append(f"PR #{pr['id']} not checked: {e}")
                continue
            for oid, r in rows.items():
                other = on_pr.get(oid)
                if r["status"] in ("Pending", "Manual") and other and RANK[other["status"]] > RANK[r["status"]]:
                    r.update(status="In review", pr=f"#{pr['id']}", pr_url=pr["url"], left=other["left"] or r["left"])
        if len(prs) > MAX_PRS:
            notes.append(f"only the first {MAX_PRS} of {len(prs)} open pull requests were checked")
    impacted = [r for r in rows.values() if r["status"] != "Not impacted"]
    order = {s: i for i, s in enumerate(("Pending", "Manual", "In review", "Completed"))}
    impacted.sort(key=lambda r: (order[r["status"]], r["type"], r["name"]))
    return dict(repo=repo, branch=branch, rows=impacted, not_impacted=len(rows) - len(impacted),
                open_prs=len(prs), notes=notes, **summarise(impacted))
