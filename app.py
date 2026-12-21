"""
SP to MI conversion - local self-service UI.
Run:  uv run sp2mi ui   (uv run sp2mi demo for sample data)

Pages
  Migration   1 Home (repo + production branch) -> 2 Executive summary -> 3 Current vs new (select)
              -> 4 Check in (feature branch, commit, push) -> 5 CI / CD (repo's pipelines on the branch, then PR)
  Management  impacted objects per repo: completed / in review / pending / manual, and % pending
Secrets typed here live only in this process's memory; they are never saved to disk.
"""
import os

import streamlit as st
import yaml

from sp_to_mi import core, ui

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

st.set_page_config(page_title=UI.get("title", "SP to MI conversion"), page_icon="🛡️", layout="wide")

ado_cfg, dbx = CFG.get("azure_devops", {}), CFG.get("databricks", {})
with st.sidebar:
    ui.side_heading("Azure DevOps")
    org = st.text_input("Organisation", ado_cfg.get("org", ""))
    project = st.text_input("Project", ado_cfg.get("project", ""))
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
st.session_state.ctx = dict(org=org, project=project, host=host, profile=profile, data=DATA, demo=DEMO, in_app=IN_APP,
                            cfg_repo=ado_cfg.get("repo", ""), cfg_branch=ado_cfg.get("branch", "main") or "main",
                            variable_group=CFG.get("variable_group", "dbx-managed-identity"),
                            title=UI.get("title", "SP to MI conversion"))

st.navigation([st.Page("views/migration.py", title="Migration", icon=":material/swap_horiz:", default=True),
               st.Page("views/management.py", title="Management", icon=":material/monitoring:")],
              position="top").run()
