"""LangGraph agent with tiered human-in-the-loop (SPEC §7.1).

    START → agent ─(no calls)→ END
              │ tool calls (classified per call)
              ├─ all Tier 1 / Tier 2 (auto) → tools_auto ─→ agent
              └─ any Tier 3 (or Tier 2 if configured) → tools_gated ─→ agent
                                     ▲ interrupt_before=["tools_gated"]

Approval resumes the graph with ``configurable.approved=True`` (+ optional edited args);
rejection injects "User rejected" ToolMessages as if ``tools_gated`` had run.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

from llm.router import parse_text_tool_calls, strip_think
from tools.base import ToolContext, ToolResult, ToolSpec, classify_call, execute_call, summarize_call

GATED = "tools_gated"
AUTO = "tools_auto"
KEEP_FULL_TOOL_MSGS = 6
OLD_TOOL_MSG_CHARS = 1200


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    pending: list[dict]
    iteration: int


@dataclass
class AgentDeps:
    llm: Callable[[], BaseChatModel]
    tools: list[ToolSpec]
    make_ctx: Callable[[str | None], ToolContext]
    system_prompt: str
    max_iterations: int = 15
    gate_tier2: bool = False
    is_cancelled: Callable[[], bool] = lambda: False
    extra: dict[str, Any] = field(default_factory=dict)


def _writer():
    try:
        return get_stream_writer()
    except Exception:
        return lambda _x: None


def compact_history(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Shorten old tool outputs so long conversations fit a small local context window."""
    out: list[AnyMessage] = []
    n = len(messages)
    for i, m in enumerate(messages):
        if isinstance(m, ToolMessage) and i < n - KEEP_FULL_TOOL_MSGS and isinstance(m.content, str) \
                and len(m.content) > OLD_TOOL_MSG_CHARS:
            m = ToolMessage(content=m.content[:OLD_TOOL_MSG_CHARS] + " …[older result shortened]",
                            tool_call_id=m.tool_call_id, name=m.name, id=m.id)
        out.append(m)
    return out


def build_graph(deps: AgentDeps, checkpointer):
    names = {s.name for s in deps.tools}
    schemas = [s.schema() for s in deps.tools]

    def agent(state: AgentState, config: RunnableConfig) -> dict:
        it = state.get("iteration", 0)
        model = deps.llm()
        final_only = it >= deps.max_iterations
        msgs: list[AnyMessage] = [SystemMessage(deps.system_prompt)] + compact_history(state["messages"])
        if final_only:
            msgs.append(HumanMessage("(System: the step limit was reached. Do not call tools. Summarize what was "
                                     "done and what is left for the user.)"))
            ai = model.invoke(msgs)
        else:
            ai = model.bind_tools(schemas).invoke(msgs)
            ai = parse_text_tool_calls(ai, names)
        if not isinstance(ai, AIMessage):
            ai = AIMessage(content=str(getattr(ai, "content", ai)))
        content = strip_think(ai.content) if isinstance(ai.content, str) else ai.content
        calls = []
        for tc in (ai.tool_calls if not final_only else []):
            calls.append({**tc, "id": tc.get("id") or "call_" + uuid.uuid4().hex[:12]})
        ai = AIMessage(content=content, tool_calls=calls, id=ai.id or None)
        ctx = deps.make_ctx(None)
        pending = [classify_call(ctx, c["id"], c["name"], c["args"]).to_dict() for c in calls]
        if pending:
            _writer()({"type": "plan_add", "steps": [
                {"id": p["id"], "title": summarize_call(p["name"], p["args"]), "tool": p["name"], "tier": p["tier"]}
                for p in pending]})
        return {"messages": [ai], "pending": pending, "iteration": it + 1}

    def route(state: AgentState) -> str:
        pending = state.get("pending") or []
        if not pending:
            return END
        top = max(p["tier"] for p in pending)
        if top >= 3 or (top == 2 and deps.gate_tier2):
            return GATED
        return AUTO

    def _run(state: AgentState, config: RunnableConfig, gated: bool) -> dict:
        conf = (config or {}).get("configurable", {})
        approved = bool(conf.get("approved")) if gated else True
        overrides = conf.get("overrides") or {}
        write = _writer()
        out: list[ToolMessage] = []
        for p in state.get("pending") or []:
            cid, name = p["id"], p["name"]
            args = overrides.get(cid, p["args"]) if gated else p["args"]
            write({"type": "tool.call", "call_id": cid, "tool": name, "tier": p["tier"], "args": args,
                   "summary": summarize_call(name, args)})
            if not approved:
                res = ToolResult(False, "Not executed: user approval is missing.")
            elif deps.is_cancelled():
                res = ToolResult(False, "Cancelled by user.")
            elif p.get("error") and cid not in overrides:
                res = ToolResult(False, p["error"])
            else:
                res = execute_call(deps.make_ctx(cid), name, args)
            write({"type": "tool.result", "call_id": cid, "tool": name, **res.to_event()})
            out.append(ToolMessage(content=res.for_model(), tool_call_id=cid, name=name,
                                   status="success" if res.ok else "error"))
        return {"messages": out, "pending": []}

    def tools_auto(state: AgentState, config: RunnableConfig) -> dict:
        return _run(state, config, gated=False)

    def tools_gated(state: AgentState, config: RunnableConfig) -> dict:
        return _run(state, config, gated=True)

    g = StateGraph(AgentState)
    g.add_node("agent", agent)
    g.add_node(AUTO, tools_auto)
    g.add_node(GATED, tools_gated)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", route, [AUTO, GATED, END])
    g.add_edge(AUTO, "agent")
    g.add_edge(GATED, "agent")
    return g.compile(checkpointer=checkpointer, interrupt_before=[GATED])
