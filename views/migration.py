"""Migration wizard: Home -> Executive summary -> Current vs new -> Check in -> CI / CD."""
import time

import pandas as pd
import streamlit as st

from sp_to_mi import access, ado, core, llm, tools, ui
from sp_to_mi.app_common import (AREAS, SS, P, area_of, gate, header, inactive, masked, pick_branch, pick_repo,
                                 prereq_panel, save_identities, status_badge)

STEPS = ["Home", "Executive summary", "Current vs new", "Check in", "CI / CD"]
VALUE_KEYS = {"MI_APPLICATION_ID": "mi_val", "NOTIFICATION_GROUP": "ng_val", "DBX_ACCESS_GROUP": "ag_val"}
c = SS.ctx
step = SS.setdefault("step", 0)
scan, ck = SS.get("scan"), SS.get("checkin")


def go(n):
    SS.step = n
    st.rerun()


def nav(next_label=None, next_ok=True):
    st.write("")
    b, _, n = st.columns([1, 3, 1.4])
    if step and b.button("← Back", key=f"back{step}", width="stretch"):
        go(step - 1)
    if next_label and n.button(next_label, type="primary", disabled=not next_ok, key=f"next{step}", width="stretch"):
        go(step + 1)


def typed_values():
    """Target identity values typed in step 3 (memory only)."""
    return {env: SS.get(k, "") for env, k in VALUE_KEYS.items() if SS.get(k)}


def objects():
    """Scanned objects in the chosen scope, with their status on the production branch."""
    areas = {AREAS[s] for s in scan["scopes"]}
    out = []
    for r in scan["session"].list_objects():
        st_ = scan["statuses"][r["id"]]
        if area_of(r["type"]) in areas:
            out.append({**r, "area": area_of(r["type"]), "status_now": st_["status"],
                        "changes": "; ".join(st_["todo"]) or "-", "manual": "; ".join(st_["manual"]) or "-"})
    return out


CATS = [("SP / person → managed identity", ("run_as", "service principal", "owner", "token auth")),
        ("Emails → notification group", ("email",)), ("People → access group", ("permission",))]


def cats(objs):
    return {name: sum(any(k in o["changes"] for k in keys) for o in objs if o["status_now"] == "Pending")
            for name, keys in CATS}


feature = (ck or {}).get("feature") or "no feature branch yet"
header("Service principals → managed identity for ADF, CI/CD and Databricks workflows",
       [(f"{scan['repo']} @ {scan['branch']}" if scan else "no repository yet", "ok" if scan else "none"),
        (feature, "ok" if ck and ck.get("pushed") else "none"),
        (f"Databricks: {c['profile'] or 'no profile'}", "ok" if c["profile"] else "none")])
ui.progress([(name, i < step or (i == 4 and bool(SS.get("pr")))) for i, name in enumerate(STEPS)])

# ================================================================= 1 Home
if step == 0:
    ui.section("Choose the repository", "Pick the Azure DevOps repository and its production branch. Submit checks your "
               "access, then scans the ADF pipelines, Databricks workflows and CI/CD pipelines on that branch. "
               "Read-only - nothing is changed.", "Step 1")
    if not (c["org"] and c["project"]):
        ui.callout("warn", "Set the Azure DevOps organisation and project", "In the sidebar, or in config.yaml.")
    c1, c2 = st.columns(2)
    with c1:
        repo = pick_repo("Repository", "home_repo", (scan or {}).get("repo") or c["cfg_repo"])
    with c2:
        branch = pick_branch(repo, "Production branch", "home_branch", (scan or {}).get("branch") or c["cfg_branch"])
    scopes = st.multiselect("What are you migrating?", list(access.SCOPES), default=list(access.SCOPES),
                            format_func=access.SCOPES.get, key="home_scopes")
    if st.button("Submit", type="primary", key="submit",
                 disabled=not (c["org"] and c["project"] and repo and branch and scopes)):
        SS.pop("home_error", None)
        with st.status("Checking access and scanning...", expanded=True) as status:
            status.write("Checking installation, sign-ins and access")
            SS.pre_results = access.run_checks(c["org"], c["project"], repo, branch, None, None, set(scopes))
            status.write(f"Cloning {repo} @ {branch} and finding ADF, Databricks and CI/CD objects")
            try:
                s = tools.ConversionSession(c["org"], c["project"], repo, branch, databricks_host=c["host"] or None,
                                            workdir=P(f"work/scan-{pd.Timestamp.now():%Y%m%d-%H%M%S}"),
                                            payload_dir=P("payloads"), change_log=P("change_log.csv"))
                s.scan_repo()
                status.write("Working out what has to change")
                SS.scan = dict(session=s, statuses=s.statuses(), repo=repo, branch=branch, scopes=scopes)
                for k in ("sel_ids", "compare", "checkin", "pr", "runs_cache", "agent", "ai_summary"):
                    SS.pop(k, None)
                status.update(label="Scan complete", state="complete")
            except Exception as e:  # noqa: BLE001 - show any failure
                SS.home_error = tools.redact(str(e))
                status.update(label="Scan failed", state="error")
        if SS.get("scan") and not SS.get("home_error"):
            go(1)
    if SS.get("home_error"):
        ui.callout("bad", "Couldn't scan the repository", SS.home_error)
        prereq_panel(scopes, "home")
    elif scan:
        ui.callout("info", f"Last scan: {scan['repo']} @ {scan['branch']}", "Submit again to rescan, or continue.")
        nav("Executive summary →")

# ================================================================= 2 Executive summary
elif step == 1:
    if not scan:
        go(0)
    objs = objects()
    impacted = [o for o in objs if o["status_now"] != "Not impacted"]
    pending = [o for o in impacted if o["status_now"] == "Pending"]
    manual = [o for o in impacted if o["manual"] != "-"]
    k = cats(objs)
    ui.section("Executive summary", f"{scan['repo']} @ {scan['branch']}: what's in scope for managed identity, and what "
               "the conversion will change.", "Step 2")
    ui.kpis([("Objects scanned", len(objs), "box", "info", ", ".join(AREAS[s] for s in scan["scopes"])),
             ("Need changes", len(pending), "shield", "warn" if pending else "ok", f"of {len(impacted)} impacted"),
             ("SP / person → MI", k[CATS[0][0]], "user", "warn", "objects"),
             ("Emails → group", k[CATS[1][0]], "mail", "warn", "objects"),
             ("Manual work", len(manual), "alert", "bad" if manual else "none", "flagged, not auto-changed"),
             ("Backup / unused", sum(inactive(o["status"]) for o in objs), "archive", "none", "review to decommission")])
    by_area = ", ".join(f"{a}: {sum(o['area'] == a for o in pending)} of {sum(o['area'] == a for o in objs)}"
                        for a in sorted({o["area"] for o in objs}))
    ui.callout("warn" if pending else "ok", f"{len(pending)} of {len(objs)} objects need changes" if pending
               else "Nothing left to convert in scope", by_area)
    left, right = st.columns([1, 1.6])
    with left:
        ui.section("By area")
        ui.table([dict(area=a, total=sum(o["area"] == a for o in objs),
                       pending=sum(o["area"] == a and o["status_now"] == "Pending" for o in objs),
                       done=sum(o["area"] == a and o["status_now"] == "Completed" for o in objs),
                       manual=sum(o["area"] == a and o["manual"] != "-" for o in objs))
                  for a in sorted({o["area"] for o in objs})],
                 [("area", "Area"), ("total", "Objects"), ("pending", "Need changes"), ("done", "Done"),
                  ("manual", "Manual")])
    with right:
        ui.section("Manual items", "Flagged, never changed automatically.")
        ui.table([dict(name=o["name"], why=o["manual"]) for o in manual] or [dict(name="-", why="nothing manual")],
                 [("name", "Object"), ("why", "Why")], muted=("why",))
    ui.section("What will change", "Per object, from a dry run of the converters.")
    ui.table(sorted(impacted, key=lambda o: (o["area"], o["status_now"] != "Pending", o["name"])),
             [("name", "Object"), ("type", "Type"), ("status_now", "Status"), ("changes", "Changes"),
              ("status", "Activity")], group_by="area", muted=("changes",),
             badges={"status_now": status_badge,
                     "status": lambda v: ("Backup / unused", "none") if inactive(v) else ("Active", "ok")})
    prereq_panel(scan["scopes"], "summary")
    md = "\n".join([f"# SP to MI - executive summary", f"Repository: {c['org']}/{c['project']}/{scan['repo']} @ "
                    f"{scan['branch']}", "", f"- Objects scanned: {len(objs)} ({by_area} need changes)",
                    *[f"- {name}: {n} object(s)" for name, n in k.items()], f"- Manual work: {len(manual)} object(s)", "",
                    "| Object | Type | Status | Changes |", "|---|---|---|---|",
                    *[f"| {o['name']} | {o['type']} | {o['status_now']} | {o['changes']} |" for o in impacted]])
    d1, d2, _ = st.columns([1, 1, 2])
    d1.download_button("Download summary (.md)", tools.redact(md), "executive_summary.md", key="dl_summary")
    if llm.enabled() and d2.button("AI: prioritise for leadership", key="ai_summary_btn"):
        with st.spinner("Asking the model (masked data only)..."):
            SS.ai_summary = llm.run("review_report", report=tools.redact(md),
                                    inventory=tools.redact(pd.DataFrame(impacted).to_csv(index=False))[:20000])
    if SS.get("ai_summary"):
        with st.expander("AI view", expanded=True):
            st.markdown(SS.ai_summary)
    nav("Current vs new →", next_ok=bool(pending))

# ================================================================= 3 Current vs new
elif step == 2:
    if not scan:
        go(0)
    s = scan["session"]
    objs = objects()
    ui.section("Select what to convert", "Ticked by default: objects that need changes and look active. Backups and "
               "workspace-only jobs are left for you to review.", "Step 3")
    default = SS.get("sel_ids")
    if default is None:
        default = [o["id"] for o in objs if o["status_now"] == "Pending" and not inactive(o["status"])
                   and not o["id"].startswith("WORKSPACE_ONLY")]
    df = pd.DataFrame([o for o in objs if o["status_now"] != "Not impacted"])
    if df.empty:
        ui.empty("Nothing to convert", "Every object in scope is already done.", "check")
        nav()
        st.stop()
    df.insert(0, "convert", df.id.isin(default))
    ed = st.data_editor(df[["convert", "name", "type", "status_now", "changes", "status", "id"]], hide_index=True,
                        width="stretch", key="sel_editor", disabled=["name", "type", "status_now", "changes", "status"],
                        column_config={"convert": st.column_config.CheckboxColumn("Convert"), "name": "Object",
                                       "type": "Type", "status_now": "Now", "changes": "Changes",
                                       "status": "Activity", "id": None})
    picked = ed[ed.convert]["id"].tolist()
    SS.sel_ids = picked

    ui.section("Identities", "Masked. Untick to exclude an identity: it stays unchanged in every file (e.g. another "
               "team's service principal).")
    idents = s.list_identities()
    ids = pd.DataFrame(idents)
    excluded = set()
    if not ids.empty:
        was = set(SS.get("excluded_keys", []))
        ids.insert(0, "include", ~ids.key.isin(was))
        ied = st.data_editor(ids[["include", "identity", "kind", "occurrences", "files", "key"]], hide_index=True,
                             width="stretch", key="id_editor", disabled=["identity", "kind", "occurrences", "files", "key"],
                             column_config={"include": st.column_config.CheckboxColumn("Include"),
                                            "identity": "Identity (masked)", "kind": "Kind",
                                            "occurrences": st.column_config.NumberColumn("Uses"), "files": "Files",
                                            "key": "Fingerprint"})
        excluded = set(ied.loc[~ied.include, "key"])
    extra = st.text_input("Exclude another app ID or email (hidden, kept only as a fingerprint)", type="password",
                          key="extra_excl")
    if extra:
        excluded.add(core.ident_key(extra))
    SS.excluded_keys = sorted(excluded)
    allowed = sorted({d["key"] for d in idents} - excluded)

    ui.section("Target identities", "Typed values stay in memory. The code gets variable references; the values go to "
               "the secret ADO variable group at check-in.")
    v1, v2, v3 = st.columns(3)
    v1.text_input("Managed identity app ID", type="password", key="mi_val")
    v2.text_input("Notification group email", type="password", key="ng_val")
    v3.text_input("Databricks access group", type="password", key="ag_val")
    values = typed_values()

    if st.button("Show current vs new", type="primary", key="compare_btn", disabled=not picked):
        s.allowed = set(allowed) if excluded else None
        with st.spinner("Dry run of the converters..."):
            SS.compare = dict(rows=s.compare(picked), ids=sorted(picked), excluded=sorted(excluded))
        save_identities(idents, excluded)
    cmp = SS.get("compare")
    if cmp:
        stale = cmp["ids"] != sorted(picked) or cmp["excluded"] != sorted(excluded)
        if stale:
            ui.callout("warn", "Selection changed", "Show current vs new again before checking in.")
        rows = cmp["rows"]
        for r in rows:
            refs = tools.ref_vars(r["new"])
            r["value"] = ", ".join(f"{masked(values[v])}" if v in values else f"{v}: not entered" for v in refs) or "-"
        by = lambda name: sum(r["setting"] == name for r in rows)  # noqa: E731
        ui.kpis([("Changes", len(rows), "spark", "info", f"in {len({r['id'] for r in rows})} object(s)"),
                 ("Run as → MI", by("Run as"), "user", "info", "service principal"),
                 ("SP IDs → MI", by("Service principal → managed identity"), "key", "info", "client IDs"),
                 ("Emails → group", by("Notification email"), "mail", "info", "notification group"),
                 ("People → group", by("Permission"), "shield", "info", "access group"),
                 ("ADF auth → MSI", by("ADF authentication"), "check", "info", "linked services")])
        ui.table(rows, [("object", "Object"), ("setting", "Setting"), ("where", "Where"), ("current", "Current"),
                        ("new", "New"), ("value", "Value (masked)")], group_by="object", muted=("where",),
                 badges={"setting": lambda v: (v, "info")})
        missing = [lbl for env, lbl in core.VARS.values() if env not in values]
        if missing:
            ui.callout("warn", "Enter the target identities", "Needed for the secret variable group: " + ", ".join(missing))
    nav("Check in →", next_ok=bool(cmp) and not (cmp and stale) and len(typed_values()) == 3)

# ================================================================= 4 Check in
elif step == 3:
    if not (scan and SS.get("compare")):
        go(2)
    picked, values = SS.sel_ids, typed_values()
    ui.section("Cut the feature branch and check in", f"Converts the {len(picked)} selected object(s) on a new branch "
               f"from {scan['branch']}, validates them (Jobs API 2.2, bundle validate), checks that no typed value is "
               "in any file, commits and pushes. Never touches the production branch.", "Step 4")
    c1, c2, c3 = st.columns([2, 1.2, 1.4])
    fb = c1.text_input("Feature branch", SS.get("fb_name") or
                       f"feature/mi-{scan['repo']}-{pd.Timestamp.now():%Y%m%d-%H%M}".lower(), key="fb_name")
    create_vg = c2.toggle("Store values in a secret ADO variable group", True, key="vg_on")
    vg = c3.text_input("Variable group", c["variable_group"], disabled=not create_vg, key="vg_name")
    ui.kpis([("Objects", len(picked), "box", "info", "selected in step 3"),
             ("Changes", len(SS.compare["rows"]), "spark", "info", "current → new"),
             ("Identities excluded", len(SS.get("excluded_keys", [])), "x", "none", "left unchanged"),
             ("Branch", tools.feature_name(fb).split("/", 1)[1], "branch", "info", f"from {scan['branch']}")])
    ok = gate(scan["scopes"], "checkin")
    done = bool(ck and ck.get("pushed"))

    def finish(s, status):
        """Push and store values; s is committed. Typed values are dropped from the session afterwards."""
        status.write(f"Pushing {s.feature}")
        s.push()
        vg_msg = "not requested"
        if create_vg:
            status.write(f"Storing the values in the secret variable group '{vg}'")
            try:
                core.create_variable_group(c["org"], c["project"], vg, values)
                vg_msg = f"created '{vg}'"
            except SystemExit as e:
                vg_msg = f"not created: {tools.redact(str(e))}"
        s._values = {}
        SS.checkin = dict(feature=s.feature, dest=s.dest, pushed=True, vg=vg_msg, objects=len(s.converted),
                          log=[dict(file=f, object=o, change=ch) for f, o, ch in s.log + s.scaffold_log])

    if st.button("Cut feature branch & check in", type="primary", key="checkin_btn", disabled=not ok or done):
        SS.pop("checkin_error", None)
        with st.status("Checking in...", expanded=True) as status:
            s = tools.ConversionSession(c["org"], c["project"], scan["repo"], scan["branch"], selected=picked,
                                        feature_branch=fb, databricks_host=c["host"] or None,
                                        workdir=P(f"work/{pd.Timestamp.now():%Y%m%d-%H%M%S}"), payload_dir=P("payloads"),
                                        allowed_keys=None if not SS.get("excluded_keys") else
                                        {d["key"] for d in scan["session"].idents} - set(SS.excluded_keys),
                                        values=values, allow_commit=True, change_log=P("change_log.csv"))
            try:
                status.write(f"Cloning {scan['repo']} @ {scan['branch']}")
                s.scan_repo()
                status.write(f"Creating {s.feature} and converting {len(picked)} object(s)")
                errors = []
                for oid in picked:
                    if oid not in s.items:
                        raise tools.ToolError(f"{oid} is no longer on {scan['branch']}; scan again.")
                    errors += getattr(s, tools.TOOL_FOR[oid.partition(':')[0]])(oid)["validation_errors"]
                if errors:
                    raise tools.ToolError("Validation against the Databricks Jobs API failed - nothing committed: "
                                          + "; ".join(errors))
                status.write("Validating, checking for typed values and committing")
                s.commit_changes()
                finish(s, status)
                status.update(label=f"Pushed {s.feature}", state="complete")
            except Exception as e:  # noqa: BLE001
                s._values = {}
                SS.checkin_error = tools.redact(str(e))
                status.update(label="Check-in stopped - nothing pushed", state="error")
        st.rerun()

    if llm.enabled() and not done:
        with st.expander("Or let the AI agent do the conversion (it only calls the conversion tools)"):
            instr = st.text_area("Instruction", tools.DEFAULT_INSTRUCTION + " Commit when validation passes.",
                                 key="agent_instr")
            if st.button("Run agent, then push", key="agent_btn", disabled=not ok):
                s = tools.ConversionSession(c["org"], c["project"], scan["repo"], scan["branch"], selected=picked,
                                            feature_branch=fb, databricks_host=c["host"] or None,
                                            workdir=P(f"work/agent-{pd.Timestamp.now():%Y%m%d-%H%M%S}"),
                                            payload_dir=P("payloads"), values=values, allow_commit=True,
                                            change_log=P("change_log.csv"))
                with st.status("Agent working...", expanded=True) as status:
                    try:
                        answer, steps = llm.run_agent(s, instr, on_step=lambda x: status.write(f"`{x['tool']}`"))
                        SS.agent = dict(answer=answer, steps=steps)
                        if s.committed:
                            finish(s, status)
                        else:
                            SS.checkin_error = "The agent didn't commit - see its answer below."
                    except Exception as e:  # noqa: BLE001
                        SS.checkin_error = tools.redact(str(e))
                    s._values = {}
                st.rerun()
            if SS.get("agent"):
                st.markdown(SS.agent["answer"])
                for i, x in enumerate(SS.agent["steps"], 1):
                    st.caption(f"{i}. {x['tool']} {x['args']}")

    if SS.get("checkin_error"):
        ui.callout("bad", "Check-in stopped - nothing pushed", SS.checkin_error)
    ck = SS.get("checkin")
    if ck:
        ui.callout("ok", f"Pushed {ck['feature']}", f"{ck['objects']} object(s) converted. Variable group: {ck['vg']}. "
                   f"Working copy: {ck['dest']}")
        log = pd.DataFrame(ck["log"])
        ui.table(ck["log"], [("file", "File"), ("object", "Object"), ("change", "Change")], muted=("file",),
                 badges={"change": lambda v: (v, "bad" if "WARNING" in v or "MANUAL" in v else
                                              "warn" if "excluded" in v else "ok")})
        st.download_button("Download change log", log.to_csv(index=False), "change_log.csv", key="dl_log")
    nav("CI / CD →", next_ok=bool(ck and ck.get("pushed")))

# ================================================================= 5 CI / CD
elif step == 4:
    if not (ck and ck.get("pushed")):
        go(3)
    fb, repo, prod = ck["feature"], scan["repo"], scan["branch"]
    ui.section("CI / CD", f"Your repo's pipelines run on {fb} and deploy to dev. Production deploys after the pull request "
               f"into {prod} is merged - the tool never runs anything on {prod}.", "Step 5")
    try:
        defs, defs_err = ado.pipelines(c["org"], c["project"], repo), None
    except Exception as e:  # noqa: BLE001
        defs, defs_err = [], tools.redact(str(e))
        ui.callout("bad", "Couldn't list the repo's pipelines", defs_err)
    if defs:
        names = {d["id"]: d["name"] for d in defs}
        chosen = st.multiselect("Pipelines to run on the feature branch", list(names), default=list(names),
                                format_func=names.get, key="pipes")
        st.caption("Pipelines with a CI trigger on feature/* have usually started already - check the runs below first.")
        if st.button(f"Run on {fb}", type="primary", key="run_pipes", disabled=not chosen):
            for pid in chosen:
                try:
                    ado.run_pipeline(c["org"], c["project"], pid, fb)
                except Exception as e:  # noqa: BLE001
                    st.error(f"{names[pid]}: {tools.redact(str(e))}")
            SS.pop("runs_cache", None)   # show the new runs straight away
    elif not defs_err:
        ui.callout("warn", "No pipelines found for this repository", "Create the CI/CD pipelines in Azure DevOps, or run "
                   "them from there.")

    @st.fragment(run_every=8)
    def run_status():
        """Reads the runs every few seconds while one is running (or none has started yet), else once a minute.
        Never reruns the whole page, so a click elsewhere on it is never lost."""
        cache = SS.get("runs_cache") or {}
        if cache.get("branch") != fb or cache.get("active") or time.time() - cache.get("at", 0) > 60:
            try:
                runs = ado.branch_runs(c["org"], c["project"], repo, fb)
            except Exception as e:  # noqa: BLE001
                ui.callout("bad", "Couldn't read pipeline runs", tools.redact(str(e)))
                return
            cache = SS.runs_cache = dict(branch=fb, runs=runs, at=time.time(),
                                         active=not runs or any(ado.run_state(r) == "running" for r in runs))
        runs = cache["runs"]
        ui.section("Runs on the feature branch", "Refreshes every few seconds while something is running.")
        if not runs:
            ui.empty("No runs yet", "Run the pipelines above, or wait for the push to trigger them.", "branch")
        else:
            mark = {"succeeded": "✓", "failed": "✗", "canceled": "–", "skipped": "–", "partiallySucceeded": "!"}
            table = [dict(pipeline=r["pipeline"], run=r["number"] or r["id"], state=ado.run_state(r),
                          stages=" · ".join(f"{x['name']} {mark.get(x['result'], '⟳' if x['state'] == 'inProgress' else '…')}"
                                            for x in r["stages"]) or "-", link=r["url"]) for r in runs]
            st.dataframe(pd.DataFrame(table), hide_index=True, width="stretch",
                         column_config={"pipeline": "Pipeline", "run": "Run", "state": "State", "stages": "Stages",
                                        "link": st.column_config.LinkColumn("Open", display_text="Open")})

    run_status()

    ui.section("Pull request", f"Merging it into {prod} triggers the production deployment.")
    title = st.text_input("Title", f"SP to MI conversion: {ck['objects']} object(s)", key="pr_title")
    desc = "\n".join([f"Converts {ck['objects']} object(s) from service principals / personal accounts to managed "
                      "identity and groups. Values come from the secret variable group; none are in the code.", "",
                      *[f"- {x['object']}: {x['change']}" for x in ck["log"]]])
    if llm.enabled() and st.button("AI: draft the description", key="ai_pr"):
        with st.spinner("Drafting (masked change log only)..."):
            SS.pr_desc = llm.run("review_changes", changes=tools.redact(desc)[:20000])
    desc = st.text_area("Description", SS.get("pr_desc") or desc, height=160, key="pr_desc_box")
    if st.button(f"Create pull request into {prod}", type="primary", key="create_pr", disabled=bool(SS.get("pr"))):
        try:
            SS.pr = ado.create_pr(c["org"], c["project"], repo, fb, prod, title, desc)
        except Exception as e:  # noqa: BLE001
            ui.callout("bad", "Pull request not created", tools.redact(str(e)))
    if SS.get("pr"):
        pr = SS.pr
        ui.callout("ok", f"Pull request #{pr['id']} {'already open' if pr.get('existing') else 'created'}",
                   f"{fb} → {prod}. Merge it after review to deploy to production.")
        st.link_button("Open pull request", pr["url"])
    st.page_link("views/management.py", label="Track progress on the Management page", icon=":material/monitoring:")
    nav()
