"""Conversion tools without an LLM: selection gate, identity exclusion, redaction, validation, commit guard.
Plus the LangChain agent loop with a scripted model (skipped when langchain-core isn't installed)."""
import json, os, re, subprocess
from pathlib import Path

import pytest

from sp_to_mi import core, llm, tools
from sp_to_mi.demo import SAMPLE

SECRETS = dict(MI_APPLICATION_ID="11111111-2222-3333-4444-555555555555",
               NOTIFICATION_GROUP="dataops@contoso.com", DBX_ACCESS_GROUP="dbx-admins")
GIT_ENV = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")


def leaks_raw(text):
    """Any unmasked email or GUID left in text sent to a model?"""
    return bool(core.EMAIL_RE.search(text) or re.search(core.GUID, text))


@pytest.fixture
def tmp(tmp_path, monkeypatch):
    for k, v in GIT_ENV.items():
        monkeypatch.setenv(k, v)
    run = lambda *a, cwd=None: subprocess.run(a, cwd=cwd, check=True, capture_output=True)  # noqa: E731
    run("git", "init", "-q", "--bare", str(tmp_path / "origin.git"))
    seed = tmp_path / "seed"
    run("git", "init", "-q", "-b", "main", str(seed))
    for f, c in SAMPLE.items():
        Path(seed, f).parent.mkdir(parents=True, exist_ok=True); Path(seed, f).write_text(c)
    run("git", "add", ".", cwd=seed); run("git", "commit", "-qm", "init", cwd=seed)
    run("git", "push", "-q", str(tmp_path / "origin.git"), "main", cwd=seed)
    monkeypatch.setattr(core, "clone", lambda o, p, r, b, d: run("git", "clone", "-q", "--branch", b,
                                                                  str(tmp_path / "origin.git"), d))
    monkeypatch.setattr(core, "token", lambda r: "x")
    monkeypatch.setattr(core, "repo_mode", lambda: "git")
    monkeypatch.setattr(core, "default_dbx_host", lambda: None)
    monkeypatch.setattr(core, "ALLOWED", None)
    return tmp_path


def session(tmp, **kw):
    kw = {**dict(workdir=tmp / "work", payload_dir=tmp / "payloads", change_log=tmp / "change_log.csv",
                 values=SECRETS), **kw}
    return tools.ConversionSession("o", "p", "R", "main", **kw)


def ids(tmp):
    """{object name: id} from a throwaway scan."""
    s = session(tmp, workdir=tmp / "scan")
    return {r["name"]: r["id"] for r in s.list_objects()}


def test_every_result_is_redacted(tmp):
    s = session(tmp)
    out = json.dumps([s.scan_repo(), s.list_objects(), s.list_identities(),
                      *[s.show_object(r["id"]) for r in s.list_objects()]], ensure_ascii=False)
    assert "***@contoso.com" in out, "identities should show up masked"
    assert not leaks_raw(out)


def test_only_selected_objects_and_the_right_tool(tmp):
    n = ids(tmp)
    s = session(tmp, selected={n["sales_etl"]})
    with pytest.raises(tools.ToolError, match="not selected"):
        s.convert_databricks_bundle_job(n["sales_etl_backup"])
    with pytest.raises(tools.ToolError, match="use convert_databricks_bundle_job"):
        s.convert_cicd_pipeline(n["sales_etl"])
    assert s.convert_databricks_bundle_job(n["sales_etl"])["status"] == "converted"
    with pytest.raises(tools.ToolError, match="already converted"):
        s.convert_databricks_bundle_job(n["sales_etl"])
    assert "user_name: john.smith@contoso.com" in Path(s.dest, "resources/jobs.yml").read_text(), \
        "the unselected backup job must stay untouched"


def test_preview_changes_nothing(tmp):
    n = ids(tmp)
    s = session(tmp)
    p = s.preview_conversion(n["sales_etl"])
    assert "${var.mi_application_id}" in p["diff"] and not p["validation_errors"]
    assert s.show_changes()["files_changed"] == []


def test_full_conversion_with_tools_and_commit(tmp):
    n = ids(tmp)
    selected = {i for name, i in n.items() if name != "sales_etl_backup"}
    s = session(tmp, selected=selected, feature_branch="mi-tools")
    jane = core.ident_key("jane.doe@contoso.com")
    assert s.exclude_identities([jane])["excluded_now"] == 1
    for row in s.list_objects(only_selected=True):
        res = getattr(s, row["tool"])(row["id"])
        assert not res["validation_errors"], res
    with pytest.raises(tools.ToolError, match="only be excluded before"):
        s.exclude_identities([jane])
    with pytest.raises(tools.ToolError, match="not allowed commits"):
        s.commit_changes()
    v = s.validate_changes()
    assert v["ready_to_commit"] and v["compliance"] == "ok", v

    s.allow_commit = True
    c = s.commit_changes()
    assert c["committed"] and c["feature_branch"] == "feature/mi-tools"
    repo = Path(s.dest)
    head = subprocess.run(["git", "log", "-1", "--format=%s", "feature/mi-tools"], cwd=repo,
                          capture_output=True, text=True).stdout
    assert "SP to MI conversion for 5 selected object(s)" in head
    jobs = (repo / "resources/jobs.yml").read_text()
    assert "service_principal_name: ${var.mi_application_id}" in jobs
    assert "/Users/john.smith@contoso.com/etl" in jobs, "personal path must not be rewritten"
    assert "user_name: jane.doe@contoso.com" in jobs, "excluded identity must stay unchanged"
    fin = json.loads((repo / "databricks/jobs/finance.json").read_text())
    assert fin["run_as"] == {"service_principal_name": "__MI_APPLICATION_ID__"}
    assert json.loads((repo / "linkedService/ls_dbx.json").read_text())["properties"]["typeProperties"]["authentication"] == "MSI"
    assert "mi_application_id:" in (repo / "databricks.yml").read_text(), "bundle variables declared"
    assert (tmp / "change_log.csv").exists() and (tmp / "payloads/finance.create.json").exists()
    for p in list(repo.rglob("*")) + list((tmp / "payloads").rglob("*")):
        if ".git" not in p.parts and p.is_file():
            assert not any(v in p.read_text() for v in SECRETS.values()), f"value leaked in {p}"
    assert s.commit_changes() == {"committed": False, "reason": "Nothing new since the last commit."}


def test_commit_guard_blocks_entered_values(tmp):
    n = ids(tmp)
    s = session(tmp, selected={n["azure-pipelines"]}, allow_commit=True)
    s.convert_cicd_pipeline(n["azure-pipelines"])
    Path(s.dest, "notes.txt").write_text(f"owner {SECRETS['MI_APPLICATION_ID']}")
    with pytest.raises(tools.ToolError, match="notes.txt") as err:
        s.commit_changes()
    assert SECRETS["MI_APPLICATION_ID"] not in str(err.value)


def test_manual_guidance_is_fixed_text(tmp):
    n = ids(tmp)
    g = session(tmp).manual_guidance(n["sales_etl"])
    assert any("personal /Users" in m["finding"] for m in g["manual_items"])


def test_agent_only_acts_through_tools(tmp):
    pytest.importorskip("langchain_core")
    from langchain_core.messages import AIMessage

    n = ids(tmp)
    etl = tools.redact(n["sales_etl"])

    def call(name, **args):
        return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"c{name}"}])

    class ScriptedModel:   # stands in for a chat model: asks for tool calls, then answers
        def __init__(self, script):
            self.script, self.seen = list(script), []

        def bind_tools(self, lc_tools):
            self.tools = {t.name for t in lc_tools}
            return self

        def invoke(self, msgs):
            self.seen.append(list(msgs))
            return self.script.pop(0)

    model = ScriptedModel([
        call("list_objects", only_selected=True),
        call("convert_databricks_bundle_job", object_id=etl),
        call("convert_databricks_bundle_job", object_id=n["sales_etl_backup"]),
        call("validate_changes"),
        call("commit_changes"),
        AIMessage(content="Converted sales_etl; validation passed; commit not allowed."),
    ])
    s = session(tmp, selected={n["sales_etl"]})
    answer, steps = llm.run_agent(s, "Convert sales_etl and tell john.smith@contoso.com", model=model)

    assert set(tools.TOOL_NAMES) == model.tools
    assert answer.startswith("Converted sales_etl")
    res = [json.loads(st["result"]) for st in steps]
    assert res[1]["status"] == "converted"
    assert "not selected" in res[2]["error"]
    assert res[3]["ready_to_commit"] is True
    assert "not allowed commits" in res[4]["error"]
    assert "${var.mi_application_id}" in Path(s.dest, "resources/jobs.yml").read_text()
    sent = "\n".join(str(m.content) for m in model.seen[-1])
    assert "j***@contoso.com" in sent and not leaks_raw(sent), "model must only see masked data"


def test_tool_list_cli(capsys, monkeypatch):
    monkeypatch.setattr("sys.argv", ["sp2mi-agent", "--list-tools"])
    tools.main()
    out = capsys.readouterr().out
    assert all(n in out for n in tools.TOOL_NAMES) and len(tools.TOOL_NAMES) == 16
