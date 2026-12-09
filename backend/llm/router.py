"""Hybrid Local/Cloud LLM router (SPEC §7.3).

All providers are reached through the OpenAI-compatible Chat Completions API:
``llama-server`` locally, or OpenAI / Anthropic (OpenAI SDK compatibility endpoint) /
OpenRouter in the cloud. There is never a silent fallback from local to cloud.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage

from core.errors import LLMError, ModelNotReady, ValidationFailed
from core.settings import PROVIDERS, Settings
from llm.llama_manager import LlamaManager


def describe(settings: Settings, llama: LlamaManager) -> dict:
    mode = settings.get("llm.mode", "local")
    if mode == "cloud":
        provider = settings.get("llm.cloud.provider")
        return {"mode": "cloud", "provider": provider, "model": settings.get(f"llm.cloud.models.{provider}"),
                "state": "ready" if settings.api_key(provider) else "no_key"}
    st = llama.status()
    return {"mode": "local", "provider": "llama.cpp", "model": st["model"], "state": st["state"],
            "error": st["error"]}


def endpoint(settings: Settings, llama: LlamaManager, mode: str | None = None) -> dict:
    """Resolve ``{base_url, api_key, model, provider}`` for the current mode (or ``mode``), or raise."""
    mode = mode or settings.get("llm.mode", "local")
    if mode == "cloud":
        provider = settings.get("llm.cloud.provider")
        if provider not in PROVIDERS:
            raise ValidationFailed(f"Unknown provider {provider}")
        key = settings.api_key(provider)
        if not key:
            raise ModelNotReady(f"No API key set for {provider}. Add one in Settings → AI model.")
        return {"provider": provider, "base_url": settings.get(f"llm.cloud.base_urls.{provider}"), "api_key": key,
                "model": settings.get(f"llm.cloud.models.{provider}")}
    if llama.state == "sleeping":  # unloaded while idle (SPEC §27.3): load it again now
        llama.wake()
    if llama.state == "mock":
        return {"provider": "mock", "base_url": None, "api_key": None, "model": "mock"}
    if llama.state != "ready":
        msg = {
            "no_model": "No local AI model installed. Download or import one in Settings → AI model.",
            "starting": "The local AI model is still loading. Try again in a few seconds.",
            "error": f"The local AI engine failed to start: {llama.error or 'unknown error'}",
        }.get(llama.state, "The local AI engine is not running.")
        raise ModelNotReady(msg, {"state": llama.state})
    llama.touch()
    return {"provider": "local", "base_url": llama.base_url, "api_key": "sk-local", "model": "local"}


def max_tokens(provider: str, answer_style: str | None = None) -> int:
    if answer_style == "deep":
        return 4096 if provider == "local" else 8192
    return 2048 if provider == "local" else 4096


def _temperature(settings: Settings, answer_style: str | None) -> float:
    t = float(settings.get("llm.temperature", 0.2))
    return min(t, 0.1) if answer_style == "deep" else t


def get_chat_model(settings: Settings, llama: LlamaManager, *, streaming: bool = True,
                   workspaces: list[str] | None = None, mode: str | None = None,
                   answer_style: str | None = None) -> BaseChatModel:
    """``mode="cloud"`` builds the online model even in local mode (opt-in escalation, SPEC §31.1).
    ``answer_style="deep"``: room for a long answer and a lower temperature for precise wording (SPEC §39.2)."""
    ep = endpoint(settings, llama, mode)
    if ep["provider"] == "mock":
        from llm.mock import MockChatModel

        return MockChatModel(workspaces=workspaces or settings.workspace_roots())
    from langchain_openai import ChatOpenAI

    headers = {}
    if ep["provider"] == "openrouter":
        headers = {"HTTP-Referer": "https://localhost/star-desk", "X-Title": "Star Desk"}
    extra: dict[str, Any] = {}
    if ep["provider"] == "local":
        # never route loopback traffic through a corporate HTTP(S)_PROXY
        import httpx

        extra["http_client"] = httpx.Client(trust_env=False, timeout=httpx.Timeout(600, connect=10))
    return ChatOpenAI(
        **extra,
        model=ep["model"], base_url=ep["base_url"], api_key=ep["api_key"],
        temperature=_temperature(settings, answer_style), streaming=streaming,
        use_responses_api=False, max_retries=1, stream_usage=True,  # token counts for run metrics (SPEC §24.2)
        timeout=600 if ep["provider"] == "local" else 120,
        max_tokens=max_tokens(ep["provider"], answer_style), default_headers=headers or None,
    )


def test_connection(settings: Settings, llama: LlamaManager) -> dict:
    t0 = time.time()
    try:
        ep = endpoint(settings, llama)
        model = get_chat_model(settings, llama, streaming=False)
        probe_tool = {"type": "function", "function": {
            "name": "get_time", "description": "Get the current time", "parameters": {"type": "object",
                                                                                       "properties": {}}}}
        out = model.bind_tools([probe_tool]).invoke([HumanMessage("Call the get_time tool.")])
        out = parse_text_tool_calls(out, {"get_time"})
        return {"ok": True, "latency_ms": int((time.time() - t0) * 1000), "model": ep["model"],
                "provider": ep["provider"], "supports_tools": bool(getattr(out, "tool_calls", None))}
    except (ModelNotReady, ValidationFailed) as e:
        return {"ok": False, "latency_ms": int((time.time() - t0) * 1000), "error": e.message}
    except Exception as e:  # network / auth errors from the provider
        return {"ok": False, "latency_ms": int((time.time() - t0) * 1000), "error": _friendly(e)}


def _friendly(e: Exception) -> str:
    s = str(e)
    if "401" in s or "invalid_api_key" in s or "authentication" in s.lower():
        return "The API key was rejected (401). Check the key in Settings."
    if "Connection" in e.__class__.__name__ or "connect" in s.lower():
        return "Could not reach the AI service. Check your internet connection."
    return s[:500]


def wrap_llm_error(e: Exception) -> LLMError:
    return LLMError(_friendly(e))


# ---------------------------------------------------------------------------
# Text tool-call recovery for small local models (SPEC §7.3)
# ---------------------------------------------------------------------------
_TOOL_TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.DOTALL)
_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


def _loads_lenient(s: str) -> Any:
    s = s.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        start, end = s.find("{"), s.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(s[start:end + 1])
            except json.JSONDecodeError:
                return None
    return None


def _as_call(obj: Any, tool_names: set[str]) -> dict | None:
    if not isinstance(obj, dict):
        return None
    name = obj.get("name") or (obj.get("function") or {}).get("name")
    args = obj.get("arguments", obj.get("parameters", (obj.get("function") or {}).get("arguments", {})))
    if isinstance(args, str):
        args = _loads_lenient(args) or {}
    if name in tool_names and isinstance(args, dict):
        return {"name": name, "args": args, "id": "call_" + uuid.uuid4().hex[:12], "type": "tool_call"}
    return None


def strip_think(text: str) -> str:
    return THINK_RE.sub("", text or "").strip()


def parse_text_tool_calls(msg: AIMessage, tool_names: set[str]) -> AIMessage:
    """If a model wrote tool calls as text instead of native tool_calls, recover them."""
    if not isinstance(msg, AIMessage) or msg.tool_calls:
        return msg
    content = msg.content if isinstance(msg.content, str) else "".join(
        c.get("text", "") for c in msg.content if isinstance(c, dict))
    text = strip_think(content)
    calls: list[dict] = []
    for m in _TOOL_TAG_RE.finditer(text):
        c = _as_call(_loads_lenient(m.group(1)), tool_names)
        if c:
            calls.append(c)
    if not calls:
        for m in _FENCE_RE.finditer(text):
            c = _as_call(_loads_lenient(m.group(1)), tool_names)
            if c:
                calls.append(c)
    if not calls and text.startswith("{"):
        obj = _loads_lenient(text)
        items = obj if isinstance(obj, list) else [obj]
        calls = [c for c in (_as_call(o, tool_names) for o in items) if c]
    if not calls:
        return msg
    remaining = _TOOL_TAG_RE.sub("", text)
    remaining = _FENCE_RE.sub("", remaining).strip()
    if remaining.startswith("{"):
        remaining = ""
    return AIMessage(content=remaining, tool_calls=calls, id=msg.id)
