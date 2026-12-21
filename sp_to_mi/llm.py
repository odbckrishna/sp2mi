"""
Optional AI layer (LangChain). OFF by default: the tool works fully without any LLM.

Switch provider by changing variables only (.env or config.yaml), no code changes:
    LLM_PROVIDER = none | databricks | anthropic | openai | azure_openai | ollama
    LLM_MODEL    = e.g. claude-opus-5-5 / gpt-5-codex / <azure deployment name> / gemma3:4b
    LLM_API_KEY  = key for anthropic / openai / azure_openai
    LLM_ENDPOINT = Azure OpenAI endpoint or Ollama URL (optional, default http://localhost:11434)
    LLM_NUM_CTX  = Ollama context window (default 16384)
    LLM_TOOL_MODE = auto | native | json  (agent; auto falls back to JSON replies for models without tools)
Real environment variables win over .env; only LLM_* keys are read from .env.

Two uses:
  run(task, ...)          one review prompt (inventory priorities, change log + PR draft). Read-only.
  run_agent(session, ...) tool-calling agent. The model never writes or edits code: every change is made by
                          the deterministic conversion tools in tools.py, which enforce the rules themselves.

Compliance: only masked data is sent (tool results and the instruction are redacted). Entered managed
identity IDs, group emails and secrets never reach the model (no tool takes or returns them).
"""
import json, os

PROMPTS = {
    "review_report": (
        "You are reviewing an Azure service principal to managed identity migration inventory for "
        "ADF pipelines, CI/CD pipelines and Databricks workflows. Given the report and inventory CSV, "
        "give: 1) which objects to convert first and why, 2) which look like backup/decommission "
        "candidates, 3) manual risks (ADF linked services, personal /Users notebook paths, PATs, SP "
        "secrets, service connections). Be concise, use bullet points.\n\nREPORT:\n{report}\n\nINVENTORY:\n{inventory}"),
    "review_changes": (
        "Review this change log of a service principal to managed identity conversion on a feature branch. "
        "Flag anything that could break a Databricks job or ADF pipeline at deploy time, and anything "
        "that is not compliant (hardcoded identities, emails, secrets). Give a PR description at the end."
        "\n\nCHANGE LOG:\n{changes}"),
}

AGENT_SYSTEM = """You run a service principal to managed identity conversion of an Azure DevOps repo
(Databricks workflows, ADF pipelines, CI/CD pipelines) using ONLY the tools you are given.

Rules:
- Never write, edit or suggest file content yourself. Every change is made by a conversion tool.
- Only objects the user selected can be converted; the tools refuse the rest. Don't try to work around a refusal.
- Use the tool named in each object's `tool` field. Use preview_conversion first if you need to explain a change.
- For findings marked MANUAL, or anything no tool converts, call manual_guidance and pass its steps on as they are.
- Data you see is masked. Never ask for real IDs, emails or secrets.
- After converting, call validate_changes. If there are validation errors, stop and explain them; don't commit.
- Call commit_changes only if the user asked for a commit. You can never push; the user pushes and raises the PR.

Usual order: scan_repo, list_objects(only_selected=true), the convert tool for each selected object,
manual_guidance where needed, validate_changes, then commit_changes if asked.
Finish with a short summary: what was converted, validation result, manual items left, next steps for the user."""


def _dotenv():
    """LLM_* settings from .env in the working folder. Only LLM_ keys are read, and os.environ is not
    changed, so identity values someone keeps in .env never end up in this process's environment."""
    try:
        from dotenv import dotenv_values
    except ImportError:
        return {}
    return {k: v for k, v in dotenv_values(".env").items() if k.startswith("LLM_") and v}


def settings():
    cfg = {}
    try:
        import yaml
        if os.path.exists("config.yaml"):
            cfg = (yaml.safe_load(open("config.yaml")) or {}).get("llm", {}) or {}
    except ImportError:
        pass
    file_env = _dotenv()

    def var(name, default=""):   # real environment variable > .env > config.yaml / default
        v = os.getenv(name)
        return v if v is not None else file_env.get(name, default)

    return {
        "provider": str(var("LLM_PROVIDER", cfg.get("provider", "none")) or "none").lower(),
        "model": var("LLM_MODEL", cfg.get("model", "")),
        "api_key": var("LLM_API_KEY", ""),            # never stored in config.yaml
        "endpoint": var("LLM_ENDPOINT", cfg.get("endpoint", "")),
        "api_version": var("LLM_API_VERSION", cfg.get("api_version", "2024-10-21")),
        "temperature": float(var("LLM_TEMPERATURE", cfg.get("temperature", 0))),
        # Ollama only: context window. Ollama's default (2-4K tokens) is too small for the agent and reviews.
        "num_ctx": int(var("LLM_NUM_CTX", cfg.get("num_ctx", 16384))),
        # Agent: auto = native tool calling, or JSON replies for models without it (e.g. gemma3); native; json
        "tool_mode": str(var("LLM_TOOL_MODE", cfg.get("tool_mode", "auto"))).lower(),
    }


def enabled():
    return settings()["provider"] not in ("", "none")


def get_chat_model(json_mode=False):
    """The configured chat model. json_mode: replies must be one JSON object (Ollama only; for the JSON agent)."""
    s = settings()
    p = s["provider"]
    if p == "databricks":   # Databricks model serving endpoint; uses the app's own identity in Databricks Apps
        from databricks_langchain import ChatDatabricks
        return ChatDatabricks(endpoint=s["model"], temperature=s["temperature"])
    if p == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=s["model"], api_key=s["api_key"], temperature=s["temperature"])
    if p == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=s["model"], api_key=s["api_key"], temperature=s["temperature"])
    if p == "azure_openai":
        from langchain_openai import AzureChatOpenAI
        kw = dict(azure_deployment=s["model"], azure_endpoint=s["endpoint"], api_version=s["api_version"],
                  temperature=s["temperature"])
        if s["api_key"]:
            kw["api_key"] = s["api_key"]
        else:   # Entra ID sign-in, no key
            from azure.identity import DefaultAzureCredential, get_bearer_token_provider
            kw["azure_ad_token_provider"] = get_bearer_token_provider(
                DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default")
        return AzureChatOpenAI(**kw)
    if p == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=s["model"], base_url=s["endpoint"] or "http://localhost:11434",
                          temperature=s["temperature"], num_ctx=s["num_ctx"], format="json" if json_mode else None)
    raise RuntimeError(f"Unknown LLM_PROVIDER '{p}'")


def run(task, **inputs):
    """Run one prompt. Returns text, or a notice when AI is off."""
    if not enabled():
        return "AI is turned off (LLM_PROVIDER=none). Everything else works without it."
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_core.output_parsers import StrOutputParser
    chain = ChatPromptTemplate.from_template(PROMPTS[task]) | get_chat_model() | StrOutputParser()
    return chain.invoke(inputs)


def _text(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content or [])


JSON_PROTOCOL = """

This model can't call tools natively, so call them with JSON. Reply with exactly one JSON object and nothing else:
  {"tool": "<tool name>", "args": {"<argument>": <value>}}
The next message gives you the tool's result. When you are finished, reply with:
  {"answer": "<short summary for the user>"}
An object_id can be the id from list_objects or its row number `no`.

Tools:
"""
STOPPED = "Stopped after {} steps without finishing. Check the steps and the working copy."


def _catalogue(lc_tools):
    """One line per tool for the JSON protocol: name(arg: type, ...): description."""
    out = []
    for t in lc_tools.values():
        args = ", ".join(f"{k}: {v.get('type', 'any')}" for k, v in (t.args or {}).items())
        out.append(f"- {t.name}({args}): {' '.join((t.description or '').split())}")
    return "\n".join(out)


def _json_reply(text):
    """The first JSON object in a reply (tolerates code fences and chatter), or None."""
    dec, i = json.JSONDecoder(), text.find("{")
    while i != -1:
        try:
            obj, _ = dec.raw_decode(text[i:])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        i = text.find("{", i + 1)
    return None


def _native(model, lc_tools, task, call_tool, max_steps):
    from langchain_core.messages import SystemMessage, ToolMessage
    bound = model.bind_tools(list(lc_tools.values()))
    msgs = [SystemMessage(AGENT_SYSTEM), task]
    for _ in range(max_steps):
        ai = bound.invoke(msgs)
        msgs.append(ai)
        if not getattr(ai, "tool_calls", None):
            return _text(ai.content)
        for call in ai.tool_calls:
            msgs.append(ToolMessage(content=call_tool(call["name"], call.get("args") or {}), tool_call_id=call["id"]))
    return STOPPED.format(max_steps)


def _json(model, lc_tools, task, call_tool, max_steps):
    from langchain_core.messages import HumanMessage, SystemMessage
    msgs = [SystemMessage(AGENT_SYSTEM + JSON_PROTOCOL + _catalogue(lc_tools)), task]
    for _ in range(max_steps):
        ai = model.invoke(msgs)
        msgs.append(ai)
        reply = _json_reply(_text(ai.content))
        if reply is None:
            msgs.append(HumanMessage('Reply with one JSON object only: {"tool": ..., "args": {...}} or {"answer": ...}'))
        elif reply.get("tool"):
            name = str(reply["tool"])
            args = reply.get("args")
            if not isinstance(args, dict):   # small models sometimes put the arguments next to "tool"
                args = {k: v for k, v in reply.items() if k not in ("tool", "args")}
            msgs.append(HumanMessage(f"Result of {name}:\n{call_tool(name, args)}"))
        else:
            return str(reply.get("answer") or _text(ai.content))
    return STOPPED.format(max_steps)


def run_agent(session, instruction, on_step=None, max_steps=40, model=None, tool_mode=None):
    """Let the model drive the conversion tools of a tools.ConversionSession.
    Returns (final answer, steps). Each step: dict(tool, args, result). on_step(step) is called as they happen.
    tool_mode (default LLM_TOOL_MODE): auto = native tool calling, falling back to JSON replies when the model
    has no tool support (e.g. gemma3 on Ollama); native; json. Either way only the tools change anything."""
    if model is None and not enabled():
        raise RuntimeError("AI is turned off (LLM_PROVIDER=none).")
    from langchain_core.messages import HumanMessage
    from sp_to_mi import tools as T
    lc_tools = {t.name: t for t in T.langchain_tools(session)}
    mode = (tool_mode or settings()["tool_mode"]).lower()
    steps = []

    def call_tool(name, args):
        t = lc_tools.get(name)
        try:
            out = t.invoke(args) if t else json.dumps({"error": f"Unknown tool '{name}'. Tools: {', '.join(lc_tools)}"})
        except Exception as e:  # noqa: BLE001 - e.g. wrong arguments: tell the model, keep going
            out = json.dumps({"error": T.redact(f"Bad call to {name}: {e}")})
        steps.append(dict(tool=name, args=args, result=out))
        if on_step:
            on_step(steps[-1])
        return out

    task = HumanMessage(T.redact(instruction))
    if mode != "json":
        try:
            return _native(model or get_chat_model(), lc_tools, task, call_tool, max_steps), steps
        except Exception as e:
            if mode == "native" or steps or "support tools" not in str(e).lower():
                raise
    return _json(model or get_chat_model(json_mode=True), lc_tools, task, call_tool, max_steps), steps
