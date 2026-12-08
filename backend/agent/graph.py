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

import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Callable, Iterable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

from llm.router import parse_text_tool_calls, strip_think
from tools.base import ToolContext, ToolResult, ToolSpec, available_specs, classify_call, execute_call, summarize_call

GATED = "tools_gated"
AUTO = "tools_auto"
KEEP_FULL_TOOL_MSGS = 6
OLD_TOOL_MSG_CHARS = 1200


# ---------------------------------------------------------------------------
# Dynamic tool filtering (SPEC §15.6): send only relevant tool schemas each turn
# ---------------------------------------------------------------------------
CORE_GROUP = "files"
# Strong patterns name the app / file type explicitly (weight 3); weak ones are topical hints (weight 1).
GROUP_KEYWORDS: dict[str, tuple[str, str]] = {
    "excel": (r"excel|xlsx|xlsm|\bxls\b|csv|tsv|spreadsheet|workbook",
              r"\bsheet|column|\brows?\b|pivot|tracker|ledger|budget|lookup|totals?\b|\bsum\b|average|group by|"
              r"dedup|duplicates?|table"),
    "pdf": (r"pdf|ocr|scanned|screenshot|\.png|\.jpe?g|tiff?",
            r"\bscans?\b|image|photo|receipts?|invoices?|extract text"),
    "word": (r"\bword\b|docx|dotx|\{\{|placeholder",
             r"document|memo|minutes|letter|contract|\bnoc\b|template|agreement|proposal|report\b"),
    "ppt": (r"powerpoint|pptx|potx|\bppt\b|slides?|deck|presentation", r"\bpitch\b|keynote"),
    "archive": (r"\bzip\b|\.zip|unzip|archive", r"compress|bundle"),
    "outlook": (r"outlook|e-?mails?|\bmail\b|inbox", r"drafts?\b|\bsend\b|attachments?|reply|sender|forward"),
    "batch": (r"\b(every|each|all (the |my |of the )?)\s*(\w+ )?(files?|pdfs?|invoices?|documents?|docs|contracts?|"
              r"resumes?|cvs?|receipts?|statements?|reports?|scans?|letters?)\b|\bbatch\b|\bbulk\b|in bulk",
              r"\b\d{2,}\s+(files|pdfs|invoices|documents|contracts|resumes|cvs|receipts)|one row per|"
              r"whole folder|entire folder|folder of"),
    "rag": (r"semantic|which (files?|documents?|docs|contracts?|reports?|pdfs?|decks?|policies|policy)\b|"
            r"where (do|did|does|is|are|was)\b.*\b(mention|say|said|talk|discuss|cover|defined)|"
            r"\bmentions?\b|indexed|knowledge base|across (all )?(my )?(files|documents|folders)",
            r"\bfind\b|search|look up|policy|policies|clause|cite|sources?|according to|what does .* say"),
    "audio": (r"\b(audio|recordings?|recorded|voice ?notes?|voice memos?|transcri\w*|mp3|wav|m4a|ogg|podcast)\b",
              r"\bcall recording|dictation|listen"),
    "diff": (r"\bcompare\b|\bcomparison\b|\bdiff\b|redline|red-line|what (has |have )?changed|changes between|"
             r"track(ed)? changes|differences? between",
             r"\bversions?\b|\brevised\b|\bold and new\b|\bv\d\b"),
    "calendar": (r"calendar|invite|appointment|meetings? (today|tomorrow|this|next)|my meetings|book a meeting|"
                 r"schedule a meeting|set up a meeting",
                 r"meeting(?!\s*(notes|minutes))|agenda|\bevents?\b|availability|free slot|this week|next week"),
}
EXT_GROUPS: dict[str, str] = {
    **{e: "excel" for e in (".xlsx", ".xlsm", ".xls", ".csv", ".tsv")},
    **{e: "pdf" for e in (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")},
    **{e: "word" for e in (".docx", ".dotx", ".docm")},
    **{e: "ppt" for e in (".pptx", ".potx", ".pptm")},
    ".zip": "archive",
    **{e: "outlook" for e in (".msg", ".eml")},
    **{e: "audio" for e in (".mp3", ".wav", ".m4a", ".ogg")},
}
# v1.3 Live Office: phrases that mean "the file I have open right now"
LIVE_PATTERN = (r"\b(open|opened|current|active|this|my)\s+(excel\s+)?(work\s?book|sheet|spreadsheet|slide|deck|"
                r"presentation|document|doc|memo|email|e-mail|reply)\b|\blive\b|selected (cells|text|rows)|"
                r"\bselection\b|what i'?m (looking at|working on)|in front of me|on (my )?screen")
LIVE_GROUPS = {"excel": "excel_live", "ppt": "ppt_live", "word": "word_live", "outlook": "outlook_live"}
LIVE_APP_GROUP = {"excel": "excel", "powerpoint": "ppt", "word": "word", "outlook": "outlook"}
DEFAULT_GROUPS = ("excel", "pdf", "word")
DEFAULT_SCHEMA_BUDGET_TOKENS = 3600


@dataclass
class ToolSelection:
    groups: set[str]
    reasons: dict[str, str]
    est_tokens: int
    dropped: list[str] = field(default_factory=list)


def schema_tokens(specs: Iterable[ToolSpec]) -> int:
    """Rough token estimate of the tool schemas sent to the model (JSON chars / 4)."""
    return sum(len(json.dumps(s.schema(), separators=(",", ":"))) for s in specs) // 4


def select_tools(text: str, context_files: Iterable[str] = (), previous: Iterable[str] = (),
                 all_groups: bool = False, budget_tokens: int = DEFAULT_SCHEMA_BUDGET_TOKENS,
                 specs: list[ToolSpec] | None = None, live: dict | None = None,
                 routing: list[dict] | None = None) -> ToolSelection:
    """Pick tool groups for one turn from the message, attached file extensions and the previous turn.

    ``live``: the Live Office context the UI sent ({"app": "excel", ...}) — its *_live tools replace the
    on-disk tools for that app (unless a file of that type is attached). ``routing``: MCP server groups
    ({"group", "words", "always"}) from tools.mcp_client.routing_groups()."""
    pool = specs if specs is not None else available_specs(None)
    present = {s.group for s in pool}
    if all_groups:
        return ToolSelection(set(present), {g: "cloud" for g in present}, schema_tokens(pool))
    t = (text or "").lower()
    reasons: dict[str, str] = {CORE_GROUP: "core"}
    scores: dict[str, int] = {}
    for f in context_files:
        g = EXT_GROUPS.get(Path(str(f)).suffix.lower())
        if g:
            reasons[g] = "attached"
    for g, (strong, weak) in GROUP_KEYWORDS.items():
        n = 3 * len(re.findall(strong, t)) + len(re.findall(weak, t))
        if n and g not in reasons:
            reasons[g] = "keyword"
            scores[g] = n
    # MCP servers: matched by their id/name/keywords/tool names, or always offered
    for r in routing or ():
        n = sum(3 for w in r.get("words", ()) if re.search(rf"\b{re.escape(w.lower())}\b", t))
        if r.get("always"):
            reasons.setdefault(r["group"], "always")
        elif n:
            reasons.setdefault(r["group"], "keyword")
            scores[r["group"]] = n
    # Live Office: an explicit context from the UI, or "this workbook / the open deck" in the text
    live_app = LIVE_APP_GROUP.get(str((live or {}).get("app") or "").lower())
    if live_app:
        reasons["office_live"] = "live"
        reasons[LIVE_GROUPS[live_app]] = "live"
        if reasons.get(live_app) != "attached" and live_app != "outlook":
            reasons.pop(live_app, None)
            scores.pop(live_app, None)
    elif re.search(LIVE_PATTERN, t):
        reasons.setdefault("office_live", "keyword")
        scores["office_live"] = 3
        for disk, lg in LIVE_GROUPS.items():
            if disk in scores:
                reasons.setdefault(lg, "keyword")
                scores[lg] = scores[disk] + 1
    for g in previous or ():
        reasons.setdefault(g, "previous")
    if set(reasons) == {CORE_GROUP}:
        for g in DEFAULT_GROUPS:
            reasons[g] = "default"
    groups = {g for g in reasons if g in present}

    def cost(gs: set[str]) -> int:
        return schema_tokens(s for s in pool if s.group in gs)

    dropped: list[str] = []
    est = cost(groups)
    if est > budget_tokens:
        order = sorted((g for g in groups if reasons[g] == "previous"), key=lambda g: g) + \
            sorted((g for g in groups if reasons[g] in ("default", "keyword")),
                   key=lambda g: (reasons[g] != "default", scores.get(g, 0)))
        for g in order:
            if est <= budget_tokens:
                break
            groups.discard(g)
            dropped.append(g)
            est = cost(groups)
    return ToolSelection(groups, {g: reasons[g] for g in groups}, est, dropped)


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
        usage = getattr(ai, "usage_metadata", None)  # token counts for run metrics (SPEC §24.2)
        ai = AIMessage(content=content, tool_calls=calls, id=ai.id or None, usage_metadata=usage or None)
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
