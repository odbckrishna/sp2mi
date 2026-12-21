"""
Optional AI layer (LangChain). OFF by default: the tool works fully without any LLM.

Switch provider by changing variables only (.env or config.yaml), no code changes:
    LLM_PROVIDER = none | databricks | anthropic | openai | azure_openai | ollama
    LLM_MODEL    = e.g. claude-opus-5-5 / gpt-5-codex / <azure deployment name> / llama3
    LLM_API_KEY  = key for anthropic / openai / azure_openai
    LLM_ENDPOINT = Azure OpenAI endpoint or Ollama URL (optional)

Compliance: only the masked inventory/report and change log are sent. Entered managed identity
IDs, group emails and secrets never reach the model (they are never in these inputs).
"""
import os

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
    "manual_fix": (
        "Suggest the exact change to convert this item to managed identity. Use variable references, "
        "never real IDs or emails. Item:\n{item}\n\nFile content (masked):\n{content}"),
}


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
