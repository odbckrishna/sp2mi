"""
Shared helpers for the UI pages. app.py puts the settings in st.session_state.ctx (no secrets);
views/migration.py and views/management.py read them from here.
"""
import os

import pandas as pd
import streamlit as st

from sp_to_mi import access, ado, core, llm, ui

SS = st.session_state
AREAS = {"dbx": "Databricks", "adf": "ADF", "cicd": "CI/CD"}
STATUS_TONE = {"Completed": "ok", "In review": "info", "Pending": "warn", "Manual": "bad", "Not impacted": "none"}
PRE_STATUS = {"ready": ("Ready", "ok"), "missing": ("Missing", "bad"), "confirm": ("Confirm", "warn"),
              "not needed": ("Not needed", "none")}


def ctx():
    return SS.ctx


def P(name):
    """A path in the writable data folder (outputs, working copies)."""
    return os.path.join(SS.ctx["data"], name)


def area_of(obj_type):
    return "Databricks" if obj_type.startswith("Databricks") else "ADF" if obj_type.startswith("ADF") else "CI/CD"


def inactive(hint):
    return any(k in hint for k in ("backup", "paused", "not used", "not in repo"))


def masked(value):
    """How a typed identity value is shown on screen: never in full."""
    return core.mask_id(value) if value else ""


def _memo(key, fn):
    """Per-session cache for Azure DevOps lookups (not shared between users)."""
    cache = SS.setdefault("_memo", {})
    if key not in cache:
        cache[key] = fn()
    return cache[key]


def pick_repo(label, key, default="", multi=False):
    """Repository picker: a list from Azure DevOps, or a text box when it can't be listed."""
    c = SS.ctx
    names, err = [], ""
    if c["org"] and c["project"]:
        try:
            names = _memo(("repos", c["org"], c["project"]), lambda: ado.list_repos(c["org"], c["project"]))
        except Exception as e:  # noqa: BLE001 - fall back to typing the name
            err = str(e)[:160]
    if names:
        if multi:
            return st.multiselect(label, names, default=[d for d in (default or []) if d in names] or names[:1], key=key)
        return st.selectbox(label, names, index=names.index(default) if default in names else 0, key=key)
    hint = f"Couldn't list repositories ({err}) - type the name." if err else "Type the repository name."
    if multi:
        typed = st.text_input(label + " (comma separated)", ", ".join(default or []), key=key, help=hint)
        return [r.strip() for r in typed.split(",") if r.strip()]
    return st.text_input(label, default, key=key, help=hint)


def pick_branch(repo, label, key, default="main"):
    c = SS.ctx
    names = []
    if c["org"] and c["project"] and repo:
        try:
            names = _memo(("branches", c["org"], c["project"], repo),
                          lambda: ado.list_branches(c["org"], c["project"], repo))
        except Exception:  # noqa: BLE001
            names = []
    names = [b for b in names if not b.startswith("feature/")] or names
    if names:
        return st.selectbox(label, names, index=names.index(default) if default in names else 0, key=f"{key}_{repo}",
                            help="The branch deployed to production for this repo (main, develop, ...)")
    return st.text_input(label, default, key=key, help="The branch deployed to production (main, develop, ...)")


def header(subtitle, chips):
    c = SS.ctx
    base = [("Demo data" if c["demo"] else ("Databricks App" if c["in_app"] else "Local"), "warn" if c["demo"] else "ok"),
            (f"AI: {llm.settings()['provider']}", "ok" if llm.enabled() else "none")]
    ui.hero(c["title"], subtitle, chips + base)


def prereq_panel(scopes, key):
    """Readiness from the checks run on Home. Returns (blocking, to_confirm)."""
    res = SS.get("pre_results") or {}
    rows, blocking, to_confirm = access.evaluate(res, scopes, set(SS.get("pre_confirmed", [])))
    if not res:
        title = "Prerequisites not checked"
    elif blocking:
        title = f"Prerequisites: {len(blocking)} mandatory item(s) missing"
    elif to_confirm:
        title = f"Prerequisites: confirm {len(to_confirm)} item(s) with your admin"
    else:
        title = "Prerequisites: ready"
    with st.expander(title, expanded=bool(blocking)):
        ui.table(rows, [("status", "Status"), ("requirement", "Requirement"), ("mandatory", "Mandatory"),
                        ("needed_for", "Stage"), ("detail", "Result"), ("how", "How / who grants it")],
                 badges={"status": (lambda v: PRE_STATUS[v]) if res else (lambda v: ("Not checked", "none"))},
                 muted=("detail", "how"), group_by="area", nowrap=("mandatory", "needed_for"))
        opts = [r["id"] for r in rows if r["needed_for"] != "-" and res.get(r["id"], (None,))[0] is None]
        if res and opts:
            label = {r["id"]: r["requirement"] for r in rows}
            SS.pre_confirmed = st.multiselect("Confirmed with my admin", opts, format_func=label.get, key=f"conf_{key}",
                                              default=[x for x in SS.get("pre_confirmed", []) if x in opts])
        if res:
            st.download_button("Download access request", access.access_request(rows, scopes), "access_request.md",
                               key=f"req_{key}")
    return blocking, to_confirm


def gate(scopes, key):
    """True when prerequisites pass, or the person takes responsibility."""
    blocking, _ = prereq_panel(scopes, key)
    if not blocking and SS.get("pre_results"):
        return True
    return st.checkbox("Continue anyway - I'll sort out access myself", key=f"override_{key}")


def status_badge(v):
    return (v, STATUS_TONE.get(v, "none"))


def save_identities(idents, excluded):
    """identities.csv (masked + fingerprint only), reused by the Management page and the CLI."""
    df = pd.DataFrame(idents)
    if not df.empty:
        df.assign(convert=df.key.map(lambda k: "N" if k in excluded else "Y"))[
            ["key", "identity", "kind", "occurrences", "files", "convert"]].to_csv(P("identities.csv"), index=False)
