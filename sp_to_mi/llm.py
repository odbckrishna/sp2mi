"""
Optional AI layer (LangChain). OFF by default: the tool works fully without any LLM.

Switch provider by changing variables only (.env or config.yaml), no code changes:
    LLM_PROVIDER = none | databricks | anthropic | openai | azure_openai | ollama
    LLM_MODEL    = e.g. claude-opus-5-5 / gpt-5-codex / <azure deployment name> / llama3
    LLM_API_KEY  = key for anthropic / openai / azure_openai
    LLM_ENDPOINT = Azure OpenAI endpoint or Ollama URL (optional)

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


def settings():
    cfg = {}
    try:
        import yaml
        if os.path.exists("config.yaml"):
            cfg = (yaml.safe_load(open("config.yaml")) or {}).get("llm", {}) or {}
    except ImportError:
        pass
    return {
        "provider": os.getenv("LLM_PROVIDER", cfg.get("provider", "none")).lower(),
        "model": os.getenv("LLM_MODEL", cfg.get("model", "")),
        "api_key": os.getenv("LLM_API_KEY", ""),            # never stored in config.yaml
        "endpoint": os.getenv("LLM_ENDPOINT", cfg.get("endpoint", "")),
        "api_version": os.getenv("LLM_API_VERSION", cfg.get("api_version", "2024-10-21")),
        "temperature": float(os.getenv("LLM_TEMPERATURE", cfg.get("temperature", 0))),
    }


def enabled():
    return settings()["provider"] not in ("", "none")


def get_chat_model():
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
        return ChatOllama(model=s["model"], base_url=s["endpoint"] or "http://localhost:11434")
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


def run_agent(session, instruction, on_step=None, max_steps=40, model=None):
    """Let the model drive the conversion tools of a tools.ConversionSession.
    Returns (final answer, steps). Each step: dict(tool, args, result). on_step(step) is called as they happen."""
    if model is None and not enabled():
        raise RuntimeError("AI is turned off (LLM_PROVIDER=none).")
    from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
    from sp_to_mi import tools as T
    lc_tools = {t.name: t for t in T.langchain_tools(session)}
    model = (model or get_chat_model()).bind_tools(list(lc_tools.values()))
    msgs = [SystemMessage(AGENT_SYSTEM), HumanMessage(T.redact(instruction))]
    steps = []
    for _ in range(max_steps):
        ai = model.invoke(msgs)
        msgs.append(ai)
        if not getattr(ai, "tool_calls", None):
            return _text(ai.content), steps
        for call in ai.tool_calls:
            args = call.get("args") or {}
            t = lc_tools.get(call["name"])
            try:
                out = t.invoke(args) if t else json.dumps({"error": f"Unknown tool '{call['name']}'."})
            except Exception as e:  # noqa: BLE001 - e.g. wrong arguments: tell the model, keep going
                out = json.dumps({"error": T.redact(f"Bad call to {call['name']}: {e}")})
            msgs.append(ToolMessage(content=out, tool_call_id=call["id"]))
            steps.append(dict(tool=call["name"], args=args, result=out))
            if on_step:
                on_step(steps[-1])
    return f"Stopped after {max_steps} steps without finishing. Check the steps and the working copy.", steps
