"""Management: every impacted object per repo - completed / in review / pending / manual - and % pending."""
import os

import pandas as pd
import streamlit as st

from sp_to_mi import core, tools, tracking, ui
from sp_to_mi.app_common import SS, P, header, pick_repo, status_badge

c = SS.ctx
res = SS.get("mgmt")
header("Migration status across repositories",
       [(f"{len(res)} repo(s) tracked" if res else "no repository checked yet", "ok" if res else "none")])

ui.section("Migration status", "Pick repositories to list every object that's in scope for SP to MI and where it stands "
           "on the production branch. Open pull requests count as 'In review'. Read-only.", "Management")
c1, c2 = st.columns([2, 1])
with c1:
    default = [SS.scan["repo"]] if SS.get("scan") else ([c["cfg_repo"]] if c["cfg_repo"] else [])
    repos = pick_repo("Repositories", "mgmt_repos", default, multi=True)
branch = c2.text_input("Production branch", (SS.get("scan") or {}).get("branch") or c["cfg_branch"], key="mgmt_branch",
                       help="Same branch name for every repository picked")
t1, t2 = st.columns(2)
with_prs = t1.toggle("Count open pull requests as 'In review'", True, key="mgmt_prs")
has_ids = os.path.exists(P("identities.csv"))
use_ids = t2.toggle("Respect identity exclusions (identities.csv)", has_ids, disabled=not has_ids, key="mgmt_ids",
                    help="Excluded identities don't count as pending. Saved in step 3 of Migration.")

if st.button("Refresh status", type="primary", key="mgmt_refresh", disabled=not (c["org"] and c["project"] and repos and branch)):
    allowed = core.read_identity_filter(P("identities.csv"))[0] if use_ids and has_ids else None
    out = []
    with st.status("Checking repositories...", expanded=True) as status:
        for r in repos:
            status.write(f"{r} @ {branch}")
            try:
                out.append(tracking.repo_status(c["org"], c["project"], r, branch, allowed=allowed, with_prs=with_prs))
            except Exception as e:  # noqa: BLE001 - show the others
                out.append(dict(repo=r, branch=branch, error=tools.redact(str(e)), rows=[], **tracking.summarise([])))
        status.update(label="Status updated", state="complete")
    SS.mgmt = out
    st.rerun()

if not res:
    ui.empty("No status yet", "Pick repositories and refresh.", "box")
    st.stop()

rows = [r for x in res for r in x["rows"]]
tot = tracking.summarise(rows)
ui.kpis([("Impacted objects", tot["impacted"], "box", "info", f"in {len(res)} repo(s)"),
         ("Completed", f"{tot['Completed']} · {tot['pct_complete']}%", "check", "ok", "converted on production"),
         ("In review", tot["In review"], "branch", "info", "in an open pull request"),
         ("Pending", tot["Pending"], "alert", "warn", "not converted yet"),
         ("Manual", tot["Manual"], "x", "bad", "needs hands-on work"),
         ("Pending %", f"{tot['pct_pending']}%", "spark", "warn" if tot["pct_pending"] else "ok", "of impacted objects")])
st.progress(tot["pct_complete"] / 100, text=f"{tot['pct_complete']}% complete · {tot['pct_pending']}% pending")

for x in res:
    if x.get("error"):
        ui.callout("bad", f"{x['repo']}: not checked", x["error"])
    for n in x.get("notes", []):
        ui.callout("warn", x["repo"], n)

if len(res) > 1:
    ui.section("By repository")
    ui.table([dict(repo=x["repo"], impacted=x["impacted"], done=x["Completed"], review=x["In review"],
                   pending=x["Pending"], manual=x["Manual"], pct=f"{x['pct_pending']}%") for x in res],
             [("repo", "Repository"), ("impacted", "Impacted"), ("done", "Completed"), ("review", "In review"),
              ("pending", "Pending"), ("manual", "Manual"), ("pct", "% pending")])

ui.section("Objects", "Pending: the converter would still change it. Manual: only manual work left (personal folder, "
           "secret, PAT, Spark OAuth). Objects that never had an identity aren't listed.")
show = st.multiselect("Status", list(tracking.STATUSES), default=list(tracking.STATUSES), key="mgmt_filter")
view = [r for r in rows if r["status"] in show]
ui.table(view or [dict(repo="-", name="nothing to show", status="", left="", pr="", type="")],
         [("repo", "Repository"), ("name", "Object"), ("type", "Type"), ("status", "Status"), ("left", "What's left"),
          ("pr", "PR")], badges={"status": status_badge} if view else None, muted=("left",),
         group_by="repo" if len(res) > 1 else None)
links = {r["pr"]: r["pr_url"] for r in rows if r["pr_url"]}
if links:
    st.markdown("Open pull requests: " + " · ".join(f"[{k}]({v})" for k, v in links.items()))
if rows:
    st.download_button("Download status (.csv)", pd.DataFrame(rows).drop(columns=["pr_url"]).to_csv(index=False),
                       "migration_status.csv", key="mgmt_dl")
