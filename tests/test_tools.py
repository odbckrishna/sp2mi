"""Conversion tools without an LLM: selection gate, identity exclusion, redaction, validation, commit guard.
Plus the LangChain agent loop with a scripted model (skipped when langchain-core isn't installed).
The `tmp` fixture (sample repo as a local origin) is in conftest.py."""
import json, os, re, subprocess
from pathlib import Path

import pytest

from sp_to_mi import core, llm, tools

SECRETS = dict(MI_APPLICATION_ID="11111111-2222-3333-4444-555555555555",
               NOTIFICATION_GROUP="dataops@contoso.com", DBX_ACCESS_GROUP="dbx-admins")


def leaks_raw(text):
    """Any unmasked email or GUID left in text sent to a model?"""
    return bool(core.EMAIL_RE.search(text) or re.search(core.GUID, text))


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
    answer, steps = llm.run_agent(s, "Convert sales_etl and tell john.smith@contoso.com", model=model,
                                  tool_mode="auto")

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


def test_agent_without_native_tool_calling_uses_json(tmp):
    """Models like gemma3 on Ollama have no tool calling: the agent falls back to JSON replies, same tools."""
    pytest.importorskip("langchain_core")
    from langchain_core.messages import AIMessage

    n = ids(tmp)

    class NoToolsModel:
        def __init__(self, replies):
            self.replies, self.seen = list(replies), []

        def bind_tools(self, lc_tools):
            class Bound:
                def invoke(self, msgs):
                    raise RuntimeError("registry.ollama.ai/library/gemma3:4b does not support tools (status code: 400)")
            return Bound()

        def invoke(self, msgs):
            self.seen.append(list(msgs))
            return AIMessage(content=self.replies.pop(0))

    model = NoToolsModel([
        '{"tool": "list_objects", "args": {"only_selected": true}}',
        'Sure:\n```json\n{"tool": "convert_databricks_bundle_job", "object_id": %s}\n```' % json.dumps(n["sales_etl"]),
        "I will now validate.",                                              # no JSON: asked again
        '{"tool": "convert_databricks_bundle_job", "args": {"object_id": %s}}' % json.dumps(n["sales_etl_backup"]),
        '{"tool": "validate_changes", "args": {}}',
        '{"answer": "Converted sales_etl; validation passed."}',
    ])
    s = session(tmp, selected={n["sales_etl"]})
    answer, steps = llm.run_agent(s, "Convert sales_etl for john.smith@contoso.com", model=model, tool_mode="auto")

    assert answer == "Converted sales_etl; validation passed."
    assert [x["tool"] for x in steps] == ["list_objects", "convert_databricks_bundle_job",
                                          "convert_databricks_bundle_job", "validate_changes"]
    assert json.loads(steps[1]["result"])["status"] == "converted"
    assert "not selected" in json.loads(steps[2]["result"])["error"], "the tools still enforce the selection"
    assert json.loads(steps[3]["result"])["ready_to_commit"] is True
    assert "${var.mi_application_id}" in Path(s.dest, "resources/jobs.yml").read_text()
    system = model.seen[0][0].content
    assert "convert_databricks_bundle_job(object_id: string)" in system and '{"answer"' in system
    sent = "\n".join(str(m.content) for m in model.seen[-1])
    assert "j***@contoso.com" in sent and not leaks_raw(sent), "model must only see masked data"


def test_agent_native_mode_does_not_fall_back(tmp):
    pytest.importorskip("langchain_core")

    class NoTools:
        def bind_tools(self, lc_tools):
            return self

        def invoke(self, msgs):
            raise RuntimeError("model does not support tools")

    with pytest.raises(RuntimeError, match="support tools"):
        llm.run_agent(session(tmp), "Convert", model=NoTools(), tool_mode="native")


def test_llm_settings_come_from_dotenv(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for k in ("LLM_PROVIDER", "LLM_MODEL", "LLM_NUM_CTX", "LLM_TOOL_MODE", "MI_APPLICATION_ID"):
        monkeypatch.delenv(k, raising=False)
    Path(tmp_path, ".env").write_text(f"LLM_PROVIDER=ollama\nLLM_MODEL=gemma3:4b\nLLM_NUM_CTX=8192\n"
                                      f"MI_APPLICATION_ID={SECRETS['MI_APPLICATION_ID']}\n")
    s = llm.settings()
    assert (s["provider"], s["model"], s["num_ctx"], s["tool_mode"]) == ("ollama", "gemma3:4b", 8192, "auto")
    assert llm.enabled()
    assert "MI_APPLICATION_ID" not in os.environ, "only LLM_ settings are read; the environment is not changed"
    monkeypatch.setenv("LLM_PROVIDER", "none")
    assert not llm.enabled(), "a real environment variable wins over .env"


def test_tool_list_cli(capsys, monkeypatch):
    monkeypatch.setattr("sys.argv", ["sp2mi-agent", "--list-tools"])
    tools.main()
    out = capsys.readouterr().out
    assert all(n in out for n in tools.TOOL_NAMES) and len(tools.TOOL_NAMES) == 17


def test_identity_filter_is_scoped_per_call_and_thread(monkeypatch):
    import threading
    monkeypatch.setattr(core, "ALLOWED", None)
    jane, seen = "jane.doe@contoso.com", {}
    with core.identity_filter({core.ident_key("someone@else.com")}):
        assert not core.allowed(jane)
        t = threading.Thread(target=lambda: seen.update(other_session=core.allowed(jane)))
        t.start(); t.join()
        with core.identity_filter(None):
            assert core.allowed(jane)
        assert not core.allowed(jane), "the outer filter is back after a nested one"
    assert seen["other_session"], "another session (thread) is never affected"
    assert core.allowed(jane) and core.ALLOWED is None, "nothing is left behind"
