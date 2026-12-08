"""In-process mock and scripted chat models.

* ``MockChatModel`` — used when llama-server is not installed (dev on Linux, UI work). It is
  honest about being a mock and can demo one real tool call (listing the workspace).
* ``ScriptedChatModel`` — deterministic responses for tests.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


def _call(name: str, args: dict) -> dict:
    return {"name": name, "args": args, "id": "call_" + uuid.uuid4().hex[:12], "type": "tool_call"}


class MockChatModel(BaseChatModel):
    workspaces: list[str] = []

    @property
    def _llm_type(self) -> str:
        return "cowork-mock"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any):  # type: ignore[override]
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        last = messages[-1]
        first = messages[0].content if messages and isinstance(messages[0].content, str) else ""
        keys = re.search(r"^Keys \(exactly\): (\[.*\])$", first, re.M)
        if keys:  # batch_process_folder asks for one JSON row per file
            import json

            try:
                cols = json.loads(keys.group(1))
            except ValueError:
                cols = []
            row = {c: "(mock mode)" for c in cols}
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=json.dumps(row)))])
        if isinstance(last, ToolMessage):
            msg = AIMessage(content=(
                "**Mock mode** — here is what the tool returned:\n\n" + str(last.content)[:1500] +
                "\n\nInstall a local model (Settings → AI model) or add a cloud API key to get real answers."))
        else:
            text = (last.content if isinstance(last, HumanMessage) else "") or ""
            text = text if isinstance(text, str) else str(text)
            if any(w in text.lower() for w in ("list", "files", "folder", "show")) and self.workspaces:
                msg = AIMessage(content="", tool_calls=[_call("list_dir", {"path": self.workspaces[0]})])
            else:
                msg = AIMessage(content=(
                    "I'm running in **mock mode** because no local AI engine is installed yet. "
                    "Open **Settings → AI model** to download or import a model (or add a cloud API key). "
                    "Try asking me to *list the files in my workspace* to see a tool in action."))
        return ChatResult(generations=[ChatGeneration(message=msg)])


class ScriptedChatModel(BaseChatModel):
    """Returns the queued responses in order. Each item is an AIMessage, a str, or a list of
    ``(tool_name, args)`` tuples meaning "call these tools"."""

    script: list[Any] = []
    calls: list[list[BaseMessage]] = []
    bound: list[list[str]] = []  # tool names offered on each bind_tools() (tests check filtering)

    @property
    def _llm_type(self) -> str:
        return "cowork-scripted"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any):  # type: ignore[override]
        self.bound.append([(t.get("function") or {}).get("name") for t in tools if isinstance(t, dict)])
        return self

    def _generate(self, messages: list[BaseMessage], stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls.append(list(messages))
        item = self.script.pop(0) if self.script else "Done."
        if isinstance(item, AIMessage):
            msg = item
        elif isinstance(item, str):
            msg = AIMessage(content=item)
        else:
            msg = AIMessage(content="", tool_calls=[_call(n, a) for n, a in item])
        return ChatResult(generations=[ChatGeneration(message=msg)])
