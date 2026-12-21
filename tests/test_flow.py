"""Guided flow: Management status (tracking), Azure DevOps guard rails, and the Migration wizard end to end
in demo mode (headless Streamlit). No Azure needed."""
import json, re, subprocess, tempfile
from pathlib import Path

import pytest

from sp_to_mi import access, ado, core, tools, tracking

SECRETS = dict(MI_APPLICATION_ID="11111111-2222-3333-4444-555555555555",
               NOTIFICATION_GROUP="dataops@contoso.com", DBX_ACCESS_GROUP="dbx-admins")
ROOT = Path(__file__).resolve().parents[1]


def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


def by_name(res):
    return {r["name"]: r["status"] for r in res["rows"]}


# ------------------------------------------------------------------ Management: status per object
def test_status_before_in_review_and_after_merge(tmp, monkeypatch):
    open_prs = []
    monkeypatch.setattr(ado, "active_prs", lambda o, p, r, target: list(open_prs))

    before = tracking.repo_status("o", "p", "R", "main")
    assert before["impacted"] == 6 and before["Pending"] == 6 and before["pct_pending"] == 100.0

    # convert everything but the backup job, with jane excluded, and push the feature branch
    jane = core.ident_key("jane.doe@contoso.com")
    scan = tools.ConversionSession("o", "p", "R", "main", workdir=tmp / "scan")
    scan.scan_repo()
    allowed = {d["key"] for d in scan.idents} - {jane}
    picked = [r["id"] for r in scan.list_objects() if r["name"] != "sales_etl_backup"]
    s = tools.ConversionSession("o", "p", "R", "main", selected=picked, feature_branch="mi-track", allowed_keys=allowed,
                                workdir=tmp / "work", payload_dir=tmp / "payloads", change_log=tmp / "log.csv",
                                values=SECRETS, allow_commit=True)
    s.scan_repo()
    for oid in picked:
        assert not getattr(s, tools.TOOL_FOR[oid.partition(":")[0]])(oid)["validation_errors"]
    s.commit_changes()
    s.push()

    # open PR from the feature branch counts as "In review"; a non-feature PR is ignored
    open_prs[:] = [dict(id=7, source="feature/mi-track", title="t", url="https://pr/7"),
                   dict(id=8, source="hotfix/other", title="t", url="https://pr/8")]
    review = tracking.repo_status("o", "p", "R", "main", allowed=allowed)
    assert review["In review"] == 5 and review["Pending"] == 1 and review["open_prs"] == 1
    assert by_name(review)["sales_etl_backup"] == "Pending"
    assert {r["pr"] for r in review["rows"] if r["status"] == "In review"} == {"#7"}

    # after the merge: done on production, except manual work and the unselected backup
    git("push", "-q", "origin", "feature/mi-track:main", cwd=s.dest)
    after = tracking.repo_status("o", "p", "R", "main", allowed=allowed, with_prs=False)
    st = by_name(after)
    assert st.pop("sales_etl") == "Manual" and st.pop("sales_etl_backup") == "Pending"
    assert set(st.values()) == {"Completed"} and after["Completed"] == 4 and after["pct_pending"] == 33.3
    assert after["not_impacted"] == 1, "the deploy template the tool adds is not counted as progress"

    # without the exclusion jane's permission on sales_etl still counts as pending
    assert by_name(tracking.repo_status("o", "p", "R", "main", with_prs=False))["sales_etl"] == "Pending"
    assert core.ALLOWED is None, "the identity filter is restored after a status check"


def test_summary_of_nothing():
    assert tracking.summarise([]) == dict(impacted=0, Completed=0, **{"In review": 0}, Pending=0, Manual=0,
                                          pct_complete=100.0, pct_pending=0.0)


# ------------------------------------------------------------------ Azure DevOps guard rails
def test_pipelines_and_prs_only_from_feature_branches(monkeypatch):
    calls = []
    monkeypatch.setattr(ado, "_call", lambda *a, **k: calls.append(a) or {})
    with pytest.raises(ado.AdoError, match="feature/"):
        ado.run_pipeline("o", "p", 11, "main")
    with pytest.raises(ado.AdoError, match="feature/"):
        ado.create_pr("o", "p", "R", "develop", "main", "t")
    with pytest.raises(ado.AdoError, match="same"):
        ado.create_pr("o", "p", "R", "feature/x", "feature/x", "t")
    assert not calls, "nothing reaches Azure DevOps"


def test_pr_text_is_redacted_and_an_open_pr_is_reused(monkeypatch):
    prs, posted = [], []

    def call(method, org, project, path, params=None, body=None):
        if method == "POST":
            posted.append(body)
            prs.append(dict(pullRequestId=41, **body))
            return prs[-1]
        return {"value": [p for p in prs if p["targetRefName"] == params["searchCriteria.targetRefName"]]}

    monkeypatch.setattr(ado, "_call", call)
    pr = ado.create_pr("o", "p", "R", "feature/mi", "main", "MI for john.smith@contoso.com",
                       f"run as {SECRETS['MI_APPLICATION_ID']}")
    assert pr["id"] == 41 and not pr["existing"] and pr["url"].endswith("/_git/R/pullrequest/41")
    sent = json.dumps(posted)
    assert "john.smith@contoso.com" not in sent and SECRETS["MI_APPLICATION_ID"] not in sent
    again = ado.create_pr("o", "p", "R", "feature/mi", "main", "t")
    assert again["existing"] and again["id"] == 41 and len(posted) == 1


@pytest.mark.parametrize("status, result, state", [("inProgress", "", "running"), ("completed", "succeeded", "succeeded"),
                                                   ("completed", "partiallySucceeded", "partial")])
def test_run_state(status, result, state):
    assert ado.run_state(dict(status=status, result=result)) == state


# ------------------------------------------------------------------ the wizard, end to end (demo mode)
@pytest.fixture
def demo_app(tmp_path, monkeypatch):
    """Demo mode isolated in tmp_path; everything demo.enable() patches is put back afterwards."""
    from sp_to_mi import demo
    for mod, names in ((core, ("token", "repo_mode", "clone", "dbx_mode", "default_dbx_host", "dbx_get",
                               "create_variable_group", "ALLOWED")), (ado, ("_call",)), (access, ("run_checks",))):
        for n in names:
            monkeypatch.setattr(mod, n, getattr(mod, n))
    monkeypatch.setitem(demo.ADO, "runs", [])
    monkeypatch.setitem(demo.ADO, "prs", [])
    monkeypatch.setattr(demo, "STAGE_SECONDS", 0.001)   # runs finish at once
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
              "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.setenv(k, "t")
    monkeypatch.setenv("SP2MI_DEMO", "1")
    monkeypatch.setenv("SP2MI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)   # no config.yaml here
    return tmp_path


def test_wizard_end_to_end(demo_app):
    pytest.importorskip("streamlit.testing.v1")
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=180)

    def step(run):
        run.run()
        assert not at.exception, [e.value for e in at.exception]
        return at

    step(at)
    origin = demo_app / "sp2mi-demo" / "origin.git"
    prod = git("--git-dir", str(origin), "rev-parse", "main")

    step(at.button(key="submit").click())                      # 1 Home: scan main
    assert at.session_state.step == 1 and at.session_state.scan["branch"] == "main"
    step(at.button(key="next1").click())                       # 2 Executive summary
    assert at.session_state.step == 2
    for env, key in (("MI_APPLICATION_ID", "mi_val"), ("NOTIFICATION_GROUP", "ng_val"), ("DBX_ACCESS_GROUP", "ag_val")):
        at.text_input(key=key).input(SECRETS[env])
    step(at.button(key="compare_btn").click())                  # 3 Current vs new
    rows = at.session_state.compare["rows"]
    assert rows and all(SECRETS["MI_APPLICATION_ID"] not in json.dumps(r) for r in rows)
    step(at.button(key="next2").click())
    assert at.session_state.step == 3
    if any(cb.key == "override_checkin" for cb in at.checkbox):
        step(at.checkbox(key="override_checkin").check())
    step(at.button(key="checkin_btn").click())                  # 4 Check in
    ck = at.session_state.checkin
    assert ck["pushed"] and ck["feature"].startswith("feature/mi-") and ck["objects"] == len(at.session_state.sel_ids)

    step(at.button(key="next3").click())                       # 5 CI / CD
    step(at.button(key="run_pipes").click())
    step(at.button(key="create_pr").click())
    assert "pr" in at.session_state, [m.value for m in at.markdown if "ull request" in m.value]
    assert at.session_state.pr["id"] == 100

    at.switch_page("views/management.py")                      # Management
    step(at)
    step(at.button(key="mgmt_refresh").click())
    res = at.session_state.mgmt[0]
    assert res["In review"] == ck["objects"] and res["Completed"] == 0 and res["pct_pending"] == 100.0

    # production branch untouched; no typed value anywhere in git history or in the data folder
    assert git("--git-dir", str(origin), "rev-parse", "main") == prod
    history = git("--git-dir", str(origin), "log", "-p", "--all")
    files = "".join(p.read_text(errors="ignore") for p in (demo_app / "data").rglob("*")
                    if p.is_file() and ".git" not in p.parts)
    for v in SECRETS.values():
        assert v not in history and v not in files, f"typed value leaked: {re.escape(v[:4])}..."
