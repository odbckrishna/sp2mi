"""
SP to MI conversion - local self-service UI.
Run:  make ui   (or: streamlit run app.py)

Pages: Settings -> Inventory & report -> Select & convert -> AI review (optional)
Secrets typed here live only in this process's memory; they are never saved to disk.
"""
import argparse, contextlib, io, os
import pandas as pd
import streamlit as st
import yaml

from sp_to_mi import access, core, llm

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
# Writable folder for outputs: local folder, or /tmp inside Databricks Apps
DATA = os.getenv("SP2MI_DATA_DIR", "/tmp/sp2mi" if IN_APP else ".")
os.makedirs(DATA, exist_ok=True)
P = lambda name: os.path.join(DATA, name)  # noqa: E731

THEMES = {   # pick in config.yaml -> ui.theme, or in the sidebar
    "azure":    {"primary": "#0078D4", "bg": "#FFFFFF", "panel": "#F3F6FA", "text": "#1B1B1B"},
    "databricks": {"primary": "#FF3621", "bg": "#FFFFFF", "panel": "#F7F4F2", "text": "#1B3139"},
    "slate":    {"primary": "#3B82F6", "bg": "#0F172A", "panel": "#1E293B", "text": "#E2E8F0"},
    "neutral":  {"primary": "#2F6F4E", "bg": "#FAFAF7", "panel": "#EFEFE8", "text": "#222222"},
}

st.set_page_config(page_title=UI.get("title", "SP to MI conversion"), page_icon="🔐", layout="wide")
theme_name = st.sidebar.selectbox("Style", list(THEMES), index=list(THEMES).index(UI.get("theme") or ("databricks" if IN_APP else "azure")))
T = THEMES[theme_name]
st.markdown(f"""<style>
 .stApp {{ background:{T['bg']}; color:{T['text']}; }}
 section[data-testid="stSidebar"] {{ background:{T['panel']}; }}
 .stButton>button {{ background:{T['primary']}; color:white; border:0; border-radius:6px; }}
 .stButton>button:disabled {{ background:{T['panel']}; color:#6b7280; border:1px solid #d1d5db; }}
 .kpi {{ background:{T['panel']}; border-left:4px solid {T['primary']}; padding:12px 16px; border-radius:6px; }}
 .kpi b {{ font-size:1.6rem; display:block; }}
 h1, h2, h3 {{ color:{T['text']}; }}
</style>""", unsafe_allow_html=True)

st.title(UI.get("title", "SP to MI conversion"))
st.caption("Service principal → managed identity for ADF, CI/CD and Databricks workflows")
if DEMO:
    st.info("Demo mode: sample repo and sample workspace on your machine. Nothing connects to Azure.")

ado = CFG.get("azure_devops", {})
dbx = CFG.get("databricks", {})
with st.sidebar:
    st.header("Settings")
    org = st.text_input("Azure DevOps organisation", ado.get("org", ""))
    project = st.text_input("Project", ado.get("project", ""))
    repo = st.text_input("Repository", ado.get("repo", ""))
    branch = st.text_input("Production branch", ado.get("branch", "main"),
                           help="main, develop... whichever is deployed to production for this project")
    profile = st.text_input("Databricks CLI profile", dbx.get("profile", "") or core.dbx_profile(),
                            help="From: databricks auth login --host <url> -p <name>")
    if profile: os.environ["DATABRICKS_CONFIG_PROFILE"] = profile
    host = st.text_input("Databricks workspace URL (optional)", dbx.get("host", "") or (core.default_dbx_host() or ""))
    st.caption(f"Running: {'Databricks App' if IN_APP else 'local'}  ·  repo: {core.repo_mode()}  ·  Databricks: {core.dbx_mode()}  ·  "
               f"AI: {llm.settings()['provider']}")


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


tab_acc, tab_inv, tab_ids, tab_conv, tab_ai = st.tabs(
    ["0 · Prerequisites", "1 · Inventory & report", "2 · Identities (include / exclude)", "3 · Select & convert",
     "4 · AI review"])

ICON = {"ready": "✅ ready", "missing": "❌ missing", "confirm": "⚠️ confirm", "not needed": "➖ not needed"}

with tab_acc:
    st.subheader("Prerequisites - check before you start")
    st.caption("Pick what you are migrating. Installation, sign-ins and access are checked live with your own "
               "az login and Databricks CLI profile. Read-only: nothing is changed.")
    scopes = st.multiselect("What are you migrating?", list(access.SCOPES), default=list(access.SCOPES),
                            format_func=access.SCOPES.get)
    c1, c2 = st.columns(2)
    mi_chk = c1.text_input("Managed identity application ID (optional, hidden)", type="password")
    grp_chk = c2.text_input("Databricks access group name (optional)")
    if st.button("Run prerequisite checks", disabled=not scopes):
        with st.spinner("Checking installation, sign-ins and access..."):
            st.session_state.pre_results = access.run_checks(org, project, repo, branch, mi_chk or None,
                                                             grp_chk or None, set(scopes))
    results = st.session_state.get("pre_results", {})
    confirmed = set(st.session_state.get("pre_confirmed", []))
    rows, blocking, to_confirm = access.evaluate(results, scopes, confirmed)
    if results:
        mand = [r for r in rows if r["mandatory"] == "yes"]
        k = st.columns(4)
        for col, (label, val) in zip(k, [("Mandatory ready", f"{sum(r['status'] == 'ready' for r in mand)}/{len(mand)}"),
                                         ("Missing", len(blocking)), ("To confirm", len(to_confirm)),
                                         ("Not needed", sum(r["status"] == "not needed" for r in rows))]):
            col.markdown(f"<div class='kpi'>{label}<b>{val}</b></div>", unsafe_allow_html=True)
        if blocking:
            st.error(f"Not ready: {len(blocking)} mandatory item(s) missing - see 'how' column, or download the access request.")
        elif to_confirm:
            st.warning(f"Almost ready: confirm {len(to_confirm)} item(s) with your admin, then tick them below.")
        else:
            st.success("Ready to start.")
    table = pd.DataFrame(rows)
    table["status"] = table["status"].map(ICON)
    st.dataframe(table[["status", "area", "requirement", "mandatory", "needed_for", "detail", "why", "how"]],
                 hide_index=True, width="stretch", height=38 * (len(table) + 1))
    conf_opts = [r["id"] for r in rows if r["needed_for"] != "-" and results.get(r["id"], (None,))[0] is None]
    if results and conf_opts:
        label = {r["id"]: r["requirement"] for r in rows}
        st.session_state.pre_confirmed = st.multiselect("I have confirmed these with my admin", conf_opts,
                                                        default=[c for c in confirmed if c in conf_opts],
                                                        format_func=label.get)
    if results:
        st.download_button("Download access request (what's missing)", access.access_request(rows, scopes),
                           "access_request.md")
    st.session_state.pre_ready = bool(results) and not blocking


def gate(where):
    """Inventory/convert need the prerequisites to pass, unless the user takes responsibility."""
    if st.session_state.get("pre_ready"):
        return True
    st.warning("Prerequisites not checked or not met (tab 0).")
    return st.checkbox("Continue anyway - I'll sort out access myself", key=f"override_{where}")


with tab_inv:
    ok_inv = gate("inv")
    if st.button("Run inventory", disabled=not (ok_inv and org and project and repo and branch)):
        res, out, err = capture(core.cmd_inventory, ns(out=P("inventory.csv"), report=P("inventory_report.md")))
        if err: st.error(err)
        if res:
            st.session_state.rows, st.session_state.report = res
            st.session_state.idents = pd.read_csv(P("identities.csv"), dtype=str).fillna("")
    rows = st.session_state.get("rows")
    if rows:
        df = pd.DataFrame(rows)
        c = st.columns(5)
        kpis = [("Objects", len(df)), ("MI candidates", (df.mi_candidate == "Y").sum()),
                ("SP/person → MI", df.identity_issues.str.contains("person|service principal|token/SP|user permissions").sum()),
                ("Hardcoded emails", df.identity_issues.str.contains("email").sum()),
                ("Backup/unused", df.status_hint.str.contains("backup|paused|not used|not in repo").sum())]
        for col, (k, v) in zip(c, kpis):
            col.markdown(f"<div class='kpi'>{k}<b>{v}</b></div>", unsafe_allow_html=True)
        st.markdown(st.session_state.report)
        st.download_button("Download inventory.csv", open(P("inventory.csv"), "rb"), "inventory.csv")
        st.download_button("Download report", st.session_state.report, "inventory_report.md")

with tab_ids:
    ids = st.session_state.get("idents")
    if ids is None:
        st.info("Run the inventory first.")
    else:
        st.caption("Every service principal app ID and email found in the repo (masked). Untick an identity to "
                   "exclude it: it stays unchanged in every file. Only ticked identities are converted.")
        c1, c2, c3 = st.columns(3)
        kinds = c1.multiselect("Kind", sorted(ids.kind.unique()))
        if c2.button("Include all"): st.session_state.id_default = True
        if c3.button("Exclude all"): st.session_state.id_default = False
        view = ids if not kinds else ids[ids.kind.isin(kinds)]
        view = view.assign(convert=view.convert.ne("N") & st.session_state.get("id_default", True))
        ed = st.data_editor(view[["convert", "identity", "kind", "occurrences", "files", "key"]], hide_index=True,
                            width="stretch", disabled=["identity", "kind", "occurrences", "files", "key"],
                            column_config={"convert": st.column_config.CheckboxColumn("include")})
        extra = st.text_input("Exclude another service principal app ID or email (hidden, stored only as a hash)",
                              type="password")
        excluded = set(ed.loc[~ed.convert, "key"]) | set(ids.loc[ids.convert.eq("N"), "key"]) - set(ed.loc[ed.convert, "key"])
        if extra:
            excluded.add(core.ident_key(extra))
        st.session_state.allowed_keys = sorted(set(ids.key) - excluded)
        st.write(f"**Included:** {len(st.session_state.allowed_keys)}   **Excluded:** {len(excluded)}")
        out = ids.assign(convert=ids.key.map(lambda k: "N" if k in excluded else "Y"))
        st.download_button("Save list (identities.csv)", out.to_csv(index=False), "identities.csv")

with tab_conv:
    rows = st.session_state.get("rows")
    if not rows:
        st.info("Run the inventory first.")
    else:
        df = pd.DataFrame(rows)
        f_type = st.multiselect("Filter by type", sorted(df.type.unique()))
        only_cand = st.checkbox("Only MI candidates", True)
        hide_old = st.checkbox("Hide backup/unused", True)
        v = df.copy()
        if f_type: v = v[v.type.isin(f_type)]
        if only_cand: v = v[v.mi_candidate == "Y"]
        if hide_old: v = v[~v.status_hint.str.contains("backup|paused|not used|not in repo")]
        sel_all = st.checkbox("Select all shown", False)
        v.insert(0, "select", sel_all)
        edited = st.data_editor(v[["select", "no", "type", "name", "identity_issues", "status_hint", "file", "id"]],
                                hide_index=True, width="stretch",
                                disabled=["no", "type", "name", "identity_issues", "status_hint", "file", "id"])
        picked = edited[edited.select]["id"].tolist()
        st.write(f"**Selected:** {len(picked)} object(s)")

        st.subheader("Feature branch & identities")
        fb = st.text_input("Feature branch name", "feature/mi-migration")
        c1, c2, c3 = st.columns(3)
        mi = c1.text_input("Managed identity application ID", type="password")
        ng = c2.text_input("Notification group email", type="password")
        ag = c3.text_input("Databricks access group", type="password")
        c4, c5 = st.columns(2)
        create_vg = c4.checkbox("Store values as secret ADO variable group")
        vg = c4.text_input("Variable group name", "dbx-managed-identity")
        push = c5.checkbox("Push feature branch")
        ok_conv = gate("conv")
        if st.button("Validate & convert selected", disabled=not (ok_conv and picked and mi and ng and ag and fb)):
            os.environ.update(MI_APPLICATION_ID=mi, NOTIFICATION_GROUP=ng, DBX_ACCESS_GROUP=ag)  # process memory only
            res, out, err = capture(core.cmd_convert, ns(
                selection=None, select=None, select_ids=picked, identities=None,
                allowed_keys=st.session_state.get("allowed_keys"), feature_branch=fb, workdir=P(f"work/{pd.Timestamp.now():%Y%m%d-%H%M%S}"),
                variable_group=vg, create_variable_group=create_vg, push=push, out=P("change_log.csv"),
                payload_dir=P("payloads"), yes=True))
            for k in ("MI_APPLICATION_ID", "NOTIFICATION_GROUP", "DBX_ACCESS_GROUP"):
                os.environ.pop(k, None)
            (st.error if err else st.success)(err or f"Done on {res['feature']}")
            st.code(out)
            if res:
                st.session_state.changes = out

with tab_ai:
    if not llm.enabled():
        st.info("AI is off. Set LLM_PROVIDER / LLM_MODEL / LLM_API_KEY in .env to turn it on "
                "(anthropic, openai, azure_openai, ollama). Nothing else needs it.")
    else:
        if st.button("Review inventory report") and st.session_state.get("report"):
            st.markdown(llm.run("review_report", report=st.session_state.report,
                                inventory=open(P("inventory.csv")).read()[:20000]))
        if st.button("Review changes / draft PR") and st.session_state.get("changes"):
            st.markdown(llm.run("review_changes", changes=st.session_state.changes[:20000]))
