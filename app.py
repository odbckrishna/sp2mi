"""
SP to MI conversion - local self-service UI.
Run:  uv run sp2mi-ui   (or: uv run streamlit run app.py);  uv run sp2mi-demo for sample data.

Steps: Prerequisites -> Inventory & report -> Identities -> Select & convert -> AI review (optional)
Secrets typed here live only in this process's memory; they are never saved to disk.
"""
import argparse, contextlib, io, json, os

import pandas as pd
import streamlit as st
import yaml

from sp_to_mi import access, core, llm, tools, ui

DEMO = os.getenv("SP2MI_DEMO") == "1"
if DEMO:
    from sp_to_mi import demo
    demo.enable()

CFG = yaml.safe_load(open("config.yaml")) if os.path.exists("config.yaml") else {}
if DEMO:
    CFG = {**CFG, "azure_devops": {"org": "contoso", "project": "DataPlatform", "repo": "adf-databricks", "branch": "main"},
           "databricks": {"profile": "demo", "host": "https://adb-demo.azuredatabricks.net"}}
UI = CFG.get("ui", {})
IN_APP = core.in_databricks_app()
DATA = os.getenv("SP2MI_DATA_DIR", "/tmp/sp2mi" if IN_APP else ".")   # writable folder for outputs
os.makedirs(DATA, exist_ok=True)
P = lambda name: os.path.join(DATA, name)  # noqa: E731
SS = st.session_state

st.set_page_config(page_title=UI.get("title", "SP to MI conversion"), page_icon="🛡️", layout="wide")

# ---------------------------------------------------------------- sidebar
ado, dbx = CFG.get("azure_devops", {}), CFG.get("databricks", {})
with st.sidebar:
    ui.side_heading("Azure DevOps")
    org = st.text_input("Organisation", ado.get("org", ""))
    project = st.text_input("Project", ado.get("project", ""))
    repo = st.text_input("Repository", ado.get("repo", ""))
    branch = st.text_input("Production branch", ado.get("branch", "main"),
                           help="main, develop... whichever is deployed to production for this project")
    ui.side_heading("Databricks")
    profile = st.text_input("CLI profile", dbx.get("profile", "") or core.dbx_profile(),
                            help="From: databricks auth login --host <url> -p <name>")
    if profile:
        os.environ["DATABRICKS_CONFIG_PROFILE"] = profile
    host = st.text_input("Workspace URL (optional)", dbx.get("host", "") or (core.default_dbx_host() or ""))
    ui.side_heading("Appearance")
    accent = st.selectbox("Accent", list(ui.ACCENTS), index=list(ui.ACCENTS).index(UI.get("accent", "Indigo"))
                          if UI.get("accent", "Indigo") in ui.ACCENTS else 0)
    st.caption("Light / dark: ⋮ menu → Settings → Theme")

ui.apply(accent)

# ---------------------------------------------------------------- header (filled at the end, so status is current)
hero_slot = st.empty()


def ns(**kw):
    base = dict(org=org, project=project, repo=repo, branch=branch, databricks_host=host or None)
    base.update(kw)
    return argparse.Namespace(**base)


def capture(fn, *args):
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            result = fn(*args)
        return result, buf.getvalue(), None
    except SystemExit as e:
        return None, buf.getvalue(), str(e)
    except Exception as e:   # noqa: BLE001 - show any failure in the UI
        return None, buf.getvalue(), f"{type(e).__name__}: {e}"


def gate(where):
    """Inventory/convert need the prerequisites to pass, unless the user takes responsibility."""
    if SS.get("pre_ready"):
        return True
    ui.callout("warn", "Prerequisites not met yet", "Run the checks in step 1, or continue at your own risk.")
    return st.checkbox("Continue anyway - I'll sort out access myself", key=f"override_{where}")


# Set in step 4, used by the agent in step 5 (typed values stay in this run's memory only).
picked, fb, typed = [], "feature/mi-migration", {}

# Tab labels must stay constant (a changed label resets the selected tab); progress is shown in the header.
t_pre, t_inv, t_ids, t_conv, t_ai = st.tabs(["1  Prerequisites", "2  Inventory", "3  Identities", "4  Convert",
                                             "5  AI review"])

STATUS = {"ready": ("Ready", "ok"), "missing": ("Missing", "bad"), "confirm": ("Confirm", "warn"),
          "not needed": ("Not needed", "none")}

# ---------------------------------------------------------------- 1 prerequisites
with t_pre:
    ui.section("Check before you start", "Pick what you are migrating. Installation, sign-ins and access are checked "
               "live with your own az login and Databricks CLI profile. Read-only - nothing is changed.", "Step 1")
    c1, c2, c3 = st.columns([2, 1.2, 1.2])
    scopes = c1.multiselect("What are you migrating?", list(access.SCOPES), default=list(access.SCOPES),
                            format_func=access.SCOPES.get)
    mi_chk = c2.text_input("Managed identity app ID (optional)", type="password")
    grp_chk = c3.text_input("Access group name (optional)")
    if st.button("Run prerequisite checks", type="primary", disabled=not scopes):
        with st.spinner("Checking installation, sign-ins and access..."):
            SS.pre_results = access.run_checks(org, project, repo, branch, mi_chk or None, grp_chk or None, set(scopes))
    results = SS.get("pre_results", {})
    rows, blocking, to_confirm = access.evaluate(results, scopes, set(SS.get("pre_confirmed", [])))
    if results:
        mand = [r for r in rows if r["mandatory"] == "yes"]
        ready = sum(r["status"] == "ready" for r in mand)
        ui.kpis([("Mandatory ready", f"{ready}/{len(mand)}", "check", "ok", "setup · inventory · convert"),
                 ("Missing", len(blocking), "x", "bad" if blocking else "none", "blocks the next steps"),
                 ("To confirm", len(to_confirm), "alert", "warn" if to_confirm else "none", "with your admin"),
                 ("Not needed", sum(r["status"] == "not needed" for r in rows), "archive", "none", "outside your scope")])
        if blocking:
            ui.callout("bad", f"Not ready - {len(blocking)} mandatory item(s) missing",
                       "See 'How' in the table, or download the access request for your admin.")
        elif to_confirm:
            ui.callout("warn", f"Almost ready - confirm {len(to_confirm)} item(s)",
                       "These can't be checked without making a change. Confirm with your admin and tick them below.")
        else:
            ui.callout("ok", "Ready to start", "Everything mandatory for your scope is in place.")
    else:
        ui.callout("info", "Not checked yet", "Choose your scope and run the checks. Takes a few seconds.")
    ui.table(rows, [("status", "Status"), ("requirement", "Requirement"), ("mandatory", "Mandatory"),
                    ("needed_for", "Stage"), ("detail", "Result"), ("how", "How / who grants it")],
             badges={"status": (lambda v: STATUS[v]) if results else (lambda v: ("Not checked", "none"))},
             muted=("detail", "how"), group_by="area", nowrap=("mandatory", "needed_for"))
    conf_opts = [r["id"] for r in rows if r["needed_for"] != "-" and results.get(r["id"], (None,))[0] is None]
    st.write("")
    if results and conf_opts:
        label = {r["id"]: r["requirement"] for r in rows}
        SS.pre_confirmed = st.multiselect("Confirmed with my admin", conf_opts, format_func=label.get,
                                          default=[c for c in SS.get("pre_confirmed", []) if c in conf_opts])
    if results:
        st.download_button("Download access request", access.access_request(rows, scopes), "access_request.md")
    SS.pre_ready = (not blocking) if results else None

# ---------------------------------------------------------------- 2 inventory
with t_inv:
    ui.section("Inventory & report", f"Scans {repo or 'the repository'} at '{branch}' and the Databricks workspace. "
               "Nothing is changed.", "Step 2")
    ok_inv = gate("inv")
    if st.button("Run inventory", type="primary", disabled=not (ok_inv and org and project and repo and branch)):
        with st.spinner("Cloning, scanning and comparing with the workspace..."):
            res, out, err = capture(core.cmd_inventory, ns(out=P("inventory.csv"), report=P("inventory_report.md")))
        if err:
            ui.callout("bad", "Inventory failed", err)
        if res:
            SS.rows, SS.report = res
            SS.idents = pd.read_csv(P("identities.csv"), dtype=str).fillna("")
    inv = SS.get("rows")
    if not inv:
        ui.empty("No inventory yet", "Run the inventory to see every workflow, pipeline and identity.", "box")
    else:
        df = pd.DataFrame(inv)
        sp = df.identity_issues.str.contains("person|service principal|token/SP|user permissions")
        old = df.status_hint.str.contains("backup|paused|not used|not in repo")
        ui.kpis([("Objects", len(df), "box", "info", "in repo and workspace"),
                 ("MI candidates", int((df.mi_candidate == "Y").sum()), "shield", "info", "need a change"),
                 ("SP / person → MI", int(sp.sum()), "user", "warn", "identity to replace"),
                 ("Hardcoded emails", int(df.identity_issues.str.contains("email").sum()), "mail", "warn", "→ group"),
                 ("Backup / unused", int(old.sum()), "archive", "none", "review for decommission")])
        by = (df.assign(sp=sp, mail=df.identity_issues.str.contains("email"), old=old)
              .groupby("type").agg(total=("id", "count"), sp=("sp", "sum"), mail=("mail", "sum"), old=("old", "sum"))
              .reset_index().to_dict("records"))
        c1, c2 = st.columns([1.1, 1])
        with c1:
            ui.section("By type")
            ui.table(by, [("type", "Type"), ("total", "Total"), ("sp", "SP / person"), ("mail", "Emails"),
                          ("old", "Backup / unused")])
        with c2:
            ui.section("Needs attention")
            manual = df[df.identity_issues.str.contains("MANUAL|service principal secret|token/SP")]
            ui.table([{"name": r.name, "type": r.type, "issue": r.identity_issues} for r in manual.itertuples()]
                     or [{"name": "-", "type": "", "issue": "nothing manual"}],
                     [("name", "Object"), ("type", "Type"), ("issue", "Why")], muted=("type",))
        ui.section("All objects", "Status hints help spot backups and jobs that exist only in the workspace.")

        def status_badge(v):
            if any(k in v for k in ("backup", "paused", "not used", "not in repo")):
                return ("Backup / unused", "none")
            return ("Active", "ok") if v.startswith("active") or "shared by" in v else ("Manual / ADF-triggered", "info")
        ui.table(df.to_dict("records"), [("no", "#"), ("name", "Name"), ("type", "Type"), ("mi_candidate", "Candidate"),
                                         ("identity_issues", "Findings"), ("status_hint", "Status"), ("last_run", "Last run")],
                 badges={"mi_candidate": lambda v: ("Yes", "warn") if v == "Y" else ("No", "ok"),
                         "status_hint": status_badge}, muted=("identity_issues", "last_run"))
        st.write("")
        d1, d2, _ = st.columns([1, 1, 3])
        d1.download_button("Download inventory.csv", open(P("inventory.csv"), "rb"), "inventory.csv")
        d2.download_button("Download report", SS.report, "inventory_report.md")

# ---------------------------------------------------------------- 3 identities
with t_ids:
    ui.section("Identities - include or exclude", "Every service principal app ID and email found in the repo, masked. "
               "Untick to exclude: that identity stays unchanged in every file.", "Step 3")
    ids = SS.get("idents")
    if ids is None:
        ui.empty("No identities yet", "Run the inventory first.", "key")
    else:
        c1, c2, c3, _ = st.columns([2, 1, 1, 2])
        kinds = c1.multiselect("Kind", sorted(ids.kind.unique()))
        if c2.button("Include all"):
            SS.id_default = True
        if c3.button("Exclude all"):
            SS.id_default = False
        view = ids if not kinds else ids[ids.kind.isin(kinds)]
        view = view.assign(convert=view.convert.ne("N") & SS.get("id_default", True))
        ed = st.data_editor(view[["convert", "identity", "kind", "occurrences", "files", "key"]], hide_index=True,
                            width="stretch", disabled=["identity", "kind", "occurrences", "files", "key"],
                            column_config={"convert": st.column_config.CheckboxColumn("Include"),
                                           "identity": "Identity (masked)", "kind": "Kind",
                                           "occurrences": st.column_config.NumberColumn("Uses"),
                                           "files": "Files", "key": "Fingerprint"})
        extra = st.text_input("Exclude another app ID or email (hidden, stored only as a fingerprint)", type="password")
        excluded = (set(ed.loc[~ed.convert, "key"]) | set(ids.loc[ids.convert.eq("N"), "key"])) - set(ed.loc[ed.convert, "key"])
        if extra:
            excluded.add(core.ident_key(extra))
        SS.allowed_keys = sorted(set(ids.key) - excluded)
        ui.kpis([("Included", len(SS.allowed_keys), "check", "ok", "will be converted"),
                 ("Excluded", len(excluded), "x", "none", "left unchanged everywhere"),
                 ("Service principals", int(ids.kind.str.startswith("service").sum()), "key", "info", "app IDs found"),
                 ("Emails", int((ids.kind == "email").sum()), "mail", "info", "addresses found")])
        out = ids.assign(convert=ids.key.map(lambda k: "N" if k in excluded else "Y"))
        st.download_button("Save list (identities.csv)", out.to_csv(index=False), "identities.csv")

# ---------------------------------------------------------------- 4 convert
with t_conv:
    ui.section("Select & convert", "Converts only what you tick, on a new feature branch. Values you type are used "
               "in memory only; the code gets variable references.", "Step 4")
    inv = SS.get("rows")
    if not inv:
        ui.empty("Nothing to convert yet", "Run the inventory first.", "branch")
    else:
        df = pd.DataFrame(inv)
        c1, c2, c3, c4 = st.columns([2.2, 1, 1, 1])
        f_type = c1.multiselect("Type", sorted(df.type.unique()))
        only_cand = c2.toggle("Only candidates", True)
        hide_old = c3.toggle("Hide backup / unused", True)
        sel_all = c4.toggle("Select all shown", False)
        v = df.copy()
        if f_type:
            v = v[v.type.isin(f_type)]
        if only_cand:
            v = v[v.mi_candidate == "Y"]
        if hide_old:
            v = v[~v.status_hint.str.contains("backup|paused|not used|not in repo")]
        v.insert(0, "select", sel_all)
        edited = st.data_editor(v[["select", "name", "type", "identity_issues", "status_hint", "file", "id"]],
                                hide_index=True, width="stretch",
                                disabled=["name", "type", "identity_issues", "status_hint", "file", "id"],
                                column_config={"select": st.column_config.CheckboxColumn("Convert"), "name": "Name",
                                               "type": "Type", "identity_issues": "Findings", "status_hint": "Status",
                                               "file": "File", "id": None})
        picked = edited[edited.select]["id"].tolist()

        ui.section("Feature branch & target identities")
        fb = st.text_input("Feature branch", "feature/mi-migration")
        c1, c2, c3 = st.columns(3)
        mi = c1.text_input("Managed identity app ID", type="password")
        ng = c2.text_input("Notification group email", type="password")
        ag = c3.text_input("Databricks access group", type="password")
        typed = {k: v for k, v in dict(MI_APPLICATION_ID=mi, NOTIFICATION_GROUP=ng, DBX_ACCESS_GROUP=ag).items() if v}
        c4, c5, c6 = st.columns([1, 1, 1])
        create_vg = c4.toggle("Store values in a secret ADO variable group")
        vg = c5.text_input("Variable group", "dbx-managed-identity", disabled=not create_vg)
        push = c6.toggle("Push feature branch")
        ui.kpis([("Selected", len(picked), "box", "info", "objects"),
                 ("Identities included", len(SS.get("allowed_keys") or []) if SS.get("idents") is not None else "all",
                  "key", "info", "from step 3"),
                 ("Branch", fb.split("/")[-1] or "-", "branch", "info", fb)])
        ok_conv = gate("conv")
        if st.button("Validate & convert", type="primary", disabled=not (ok_conv and picked and mi and ng and ag and fb)):
            os.environ.update(MI_APPLICATION_ID=mi, NOTIFICATION_GROUP=ng, DBX_ACCESS_GROUP=ag)  # process memory only
            with st.spinner("Converting, validating against the Jobs API and committing..."):
                res, out, err = capture(core.cmd_convert, ns(
                    selection=None, select=None, select_ids=picked, identities=None,
                    allowed_keys=SS.get("allowed_keys"), feature_branch=fb,
                    workdir=P(f"work/{pd.Timestamp.now():%Y%m%d-%H%M%S}"), variable_group=vg,
                    create_variable_group=create_vg, push=push, out=P("change_log.csv"),
                    payload_dir=P("payloads"), yes=True))
            for k in ("MI_APPLICATION_ID", "NOTIFICATION_GROUP", "DBX_ACCESS_GROUP"):
                os.environ.pop(k, None)
            SS.last_convert = dict(res=res, out=out, err=err)
            if res:
                SS.changes = out
        lc = SS.get("last_convert")
        if lc:
            if lc["err"]:
                ui.callout("bad", "Conversion stopped - nothing committed", lc["err"])
            else:
                log = pd.read_csv(P("change_log.csv"))
                ui.callout("ok", f"Committed on {lc['res']['feature']}",
                           "Pushed - raise a pull request." if push else "Review the working copy, then push.")
                ui.kpis([("Objects converted", len(lc["res"]["chosen"]), "box", "ok", ""),
                         ("Files changed", log.file.nunique(), "archive", "info", ""),
                         ("Changes", len(log), "spark", "info", "")])
                ui.table(log.to_dict("records"), [("file", "File"), ("object", "Object"), ("change", "Change")],
                         muted=("file",),
                         badges={"change": lambda c: (c, "bad" if "WARNING" in c or "MANUAL" in c else
                                                      "warn" if "excluded" in c else "ok")})
            with st.expander("Full log"):
                st.code(lc["out"])

# ---------------------------------------------------------------- 5 AI
with t_ai:
    ui.section("AI review", "Optional. Prioritises the inventory, reviews the change log and drafts the PR. "
               "Only masked data is sent.", "Step 5")
    if not llm.enabled():
        ui.empty("AI is off", "Set LLM_PROVIDER, LLM_MODEL and LLM_API_KEY in .env (anthropic, openai, azure_openai, "
                 "ollama, databricks). Everything else works without it.", "spark")
    else:
        c1, c2 = st.columns(2)
        if c1.button("Review inventory", type="primary", disabled=not SS.get("report")):
            st.markdown(llm.run("review_report", report=SS.report, inventory=open(P("inventory.csv")).read()[:20000]))
        if c2.button("Review changes & draft PR", disabled=not SS.get("changes")):
            st.markdown(llm.run("review_changes", changes=SS.changes[:20000]))

        ui.section("Convert with the AI agent", "The model only calls the conversion tools - the same code as step 4 - "
                   "and never writes code itself. It can convert only what you ticked in step 4, sees masked data "
                   f"only, and never pushes. {len(tools.TOOL_NAMES)} tools: " + ", ".join(tools.TOOL_NAMES) + ".")
        instruction = st.text_area("Instruction", tools.DEFAULT_INSTRUCTION, height=80)
        allow_commit = st.toggle("Let the agent commit on the feature branch (only after validation passes)")
        st.caption(f"{len(picked)} object(s) ticked in step 4 · feature branch {fb}")
        ok_agent = gate("agent")
        if st.button("Run agent", type="primary", disabled=not (ok_agent and picked)):
            session = tools.ConversionSession(
                org, project, repo, branch, selected=picked, feature_branch=fb, databricks_host=host or None,
                workdir=P(f"work/agent-{pd.Timestamp.now():%Y%m%d-%H%M%S}"), payload_dir=P("payloads"),
                allowed_keys=SS.get("allowed_keys"), values=typed, allow_commit=allow_commit,
                change_log=P("change_log.csv"))
            with st.status("Agent working...", expanded=True) as status:
                try:
                    answer, steps = llm.run_agent(session, instruction, on_step=lambda s: status.write(
                        f"`{s['tool']}` " + ("- refused / failed" if '"error"' in s["result"][:20] else "")))
                    err = None
                except Exception as e:  # noqa: BLE001 - show any failure in the UI
                    answer, steps, err = "", [], tools.redact(f"{type(e).__name__}: {e}")
                status.update(label="Agent finished" if not err else "Agent failed", state="error" if err else "complete")
            SS.agent = dict(answer=answer, steps=steps, err=err, dest=session.dest, feature=session.feature,
                            committed=session.committed)
            if session.committed:
                SS.changes = open(P("change_log.csv")).read()
        ag_run = SS.get("agent")
        if ag_run:
            if ag_run["err"]:
                ui.callout("bad", "Agent stopped", ag_run["err"])
            else:
                ui.callout("ok" if ag_run["committed"] else "info",
                           f"Committed on {ag_run['feature']}" if ag_run["committed"] else "Not committed",
                           f"Working copy: {ag_run['dest']}. Review it, then push and raise a pull request.")
                st.markdown(ag_run["answer"])
            with st.expander(f"Tool calls ({len(ag_run['steps'])})"):
                for i, s in enumerate(ag_run["steps"], 1):
                    st.markdown(f"**{i}. `{s['tool']}`** `{json.dumps(s['args'])}`")
                    st.code(s["result"], language="json")

# ---------------------------------------------------------------- header content
pre_ok = SS.get("pre_ready")
with hero_slot.container():
    ui.hero("SP to MI conversion", "Service principals → managed identity for ADF, CI/CD and Databricks workflows", [
        ("Demo data" if DEMO else ("Databricks App" if IN_APP else "Local"), "warn" if DEMO else "ok"),
        (f"{repo or 'no repo'} @ {branch}", "ok" if repo else "none"),
        (f"Databricks: {profile or 'no profile'}", "ok" if profile else "none"),
        ("Prerequisites ready" if pre_ok else "Prerequisites not checked" if pre_ok is None else "Prerequisites missing",
         "ok" if pre_ok else "none" if pre_ok is None else "bad"),
        (f"AI: {llm.settings()['provider']}", "ok" if llm.enabled() else "none"),
    ])
    ui.progress([("Prerequisites", bool(SS.get("pre_ready"))), ("Inventory", bool(SS.get("rows"))),
                 ("Identities", SS.get("allowed_keys") is not None), ("Convert", bool(SS.get("changes"))),
                 ("AI review", False)])
