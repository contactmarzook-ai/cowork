"""suggest_memory (SPEC §33.1): the assistant proposes a line for the chat's project memory.

Tier 1 because nothing is changed: the suggestion waits until the user accepts, edits or dismisses it.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from core import projects
from core.errors import CoworkError
from tools.base import ToolContext, ToolResult, tool


class SuggestArgs(BaseModel):
    text: str = Field(..., max_length=300, description="One short fact or preference worth remembering")


@tool("suggest_memory", tier=1, risk="read", group="project", summarize=lambda a: "Suggest something to remember")
def suggest_memory(ctx: ToolContext, a: SuggestArgs) -> ToolResult:
    """Suggest a lasting fact or preference for this project's memory. The user approves it; nothing is saved
    until then. Use rarely, for things useful in future chats."""
    if projects.STORE is None:
        return ToolResult(False, "Projects are not available")
    try:
        s = projects.STORE.suggest(ctx.thread_id, a.text)
    except CoworkError as e:
        return ToolResult(False, e.message)
    if s["status"] == "duplicate":
        return ToolResult(True, "Already in the project memory", data={"status": "duplicate"})
    return ToolResult(True, f"Suggested for {s['project']}'s memory (waiting for the user's approval)",
                      data={"suggestion_id": s["id"], "status": s["status"]})
