"""Agent runs, SSE event translation, approvals, threads (SPEC §4.6, §5)."""
from __future__ import annotations

import hashlib
import json
import logging
import queue
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from agent import planning
from agent.graph import GATED, REVIEW, AgentDeps, build_graph, select_tools
from agent.prompts import ANSWER_STYLES, system_prompt
from core import visual
from core.audit import AuditLog, error_code_for, target_paths
from core.db import Database
from core.observability import Metrics, RunRecorder
from core.errors import Conflict, CoworkError, NotFound, ValidationFailed
from core.settings import Settings
from llm import router
from llm.llama_manager import LlamaManager
from llm.router import strip_think
from security import pii_guard as pii
from security.backup import BackupService, now_iso
from security.sandbox import Sandbox
from tools import copyfirst
from tools import outlook as outlook_mod
from tools.base import LOCAL_RESULT_CHARS, MODEL_RESULT_CHARS, REGISTRY, Classified, ToolContext, available_specs, describe_call

log = logging.getLogger(__name__)
HEARTBEAT_S = 15
UNATTENDED = ("schedule", "hot_folder", "email_trigger")  # nobody is watching: no whole-task preview pause
# never on-screen control from these: nobody is at the PC to watch it or press Esc twice (SPEC §42.7)
NO_VISUAL_SOURCES = UNATTENDED + ("teams_chat",)


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str, ensure_ascii=False)}\n\n"


@dataclass
class RunHandle:
    run_id: str
    thread_id: str
    cancel: threading.Event = field(default_factory=threading.Event)
    # SPEC §24: which pending calls the user approved / approved with edits (resumed runs), and the run recorder
    approved_ids: set = field(default_factory=set)
    edited_ids: set = field(default_factory=set)
    # copy-first answers on the approval card: call_id -> "copy" | "original" (SPEC §41.3)
    file_choices: dict = field(default_factory=dict)
    copy_first: bool = True  # False only for the quality set, which edits scratch copies of its fixtures
    rec: RunRecorder | None = None
    # how the run ended, for run listeners (team reporting, SPEC §36): status, outputs, code, message
    outcome: dict = field(default_factory=dict)


class _DeltaFilter:
    """Streams visible assistant text, hiding <think> blocks and text-form tool calls."""

    def __init__(self) -> None:
        self.buf = ""
        self.sent = 0
        self.step = None

    def push(self, step: Any, text: str) -> str:
        if step != self.step:
            self.step, self.buf, self.sent = step, "", 0
        self.buf += text
        vis = self.buf
        if "<think>" in vis:
            head, _, tail = vis.partition("<think>")
            vis = head + (tail.split("</think>", 1)[1] if "</think>" in tail else "")
        for marker in ("<tool_call>", "```json", '{"name"'):
            if marker in vis:
                vis = vis[:vis.index(marker)]
        if vis.lstrip().startswith("{"):
            vis = ""
        # hold back a possible partial marker at the end
        hold = 0
        for marker in ("<tool_call>", "<think>", "```json", '{"name"'):
            for k in range(1, len(marker)):
                if vis.endswith(marker[:k]):
                    hold = max(hold, k)
        vis = vis[:len(vis) - hold] if hold else vis
        if len(vis) <= self.sent:
            return ""
        out = vis[self.sent:]
        self.sent = len(vis)
        return out


class AgentService:
    def __init__(self, settings: Settings, sandbox: Sandbox, backup: BackupService, llama: LlamaManager,
                 db: Database, checkpoint_path: Path):
        self.settings, self.sandbox, self.backup, self.llama, self.db = settings, sandbox, backup, llama, db
        self._cp_conn = sqlite3.connect(str(checkpoint_path), check_same_thread=False)
        # WAL + NORMAL sync: checkpoints are written after every graph step; this keeps them off the disk's
        # critical path on slow laptops without risking corruption (only the last step can be lost on power cut)
        self._cp_conn.execute("PRAGMA journal_mode=WAL")
        self._cp_conn.execute("PRAGMA synchronous=NORMAL")
        self.checkpointer = SqliteSaver(self._cp_conn)
        self.checkpointer.setup()
        self.active: dict[str, RunHandle] = {}
        self._lock = threading.Lock()
        self.llm_override: Callable[[], Any] | None = None  # tests
        self.memory = None  # core.memory.MemoryStore, wired by the app (SPEC §15.8)
        self.projects = None  # core.projects.ProjectStore, wired by the app (SPEC §33.1)
        self.audit = AuditLog(db, settings)  # SPEC §24.1
        self.run_listeners: list = []  # fn(thread_id, outcome) after every run (SPEC §36); must not raise
        self.metrics = Metrics(db)  # SPEC §24.2

    def _source(self, tid: str) -> str:
        r = self.db.one("SELECT source FROM threads WHERE thread_id=?", (tid,))
        return (r or {}).get("source") or "chat"

    def _audit_pii(self, tid: str, run_id: str | None, action: str, items: dict | list, total: int) -> None:
        """Cloud-mode privacy guard actions (SPEC §22.1) go to the audit log: auto | approved | edited."""
        desc = router.describe(self.settings, self.llama)
        labels = ", ".join(i["label"] if isinstance(i, dict) else str(i) for i in items) if items else ""
        text = {"auto": f"Masked {total} sensitive item(s) before sending online",
                "edited": f"You chose Mask & Send: {total} sensitive item(s) masked",
                "approved": f"You chose Send Anyway: {total} sensitive item(s) sent unmasked"}[action]
        self.audit.record(tool="pii_guard", run_id=run_id, thread_id=tid, source=self._source(tid),
                          llm_mode=desc.get("mode"), model=desc.get("model"), tier=None, approval_status=action,
                          ok=True, summary=f"{text}{f' ({labels})' if labels else ''}")

    # ------------------------------------------------------------------
    # threads
    # ------------------------------------------------------------------
    def create_thread(self, title: str | None = None, project_id: str | None = None) -> dict:
        if project_id and self.projects is not None:
            self.projects.get(project_id)  # NotFound for an unknown project
        tid = "th_" + uuid.uuid4().hex[:12]
        now = now_iso()
        self.db.execute("INSERT INTO threads(thread_id,title,created_at,updated_at,project_id) VALUES (?,?,?,?,?)",
                        (tid, title or "New chat", now, now, project_id or None))
        return {"thread_id": tid, "title": title or "New chat", "updated_at": now, "project_id": project_id or None}

    def list_threads(self, q: str | None = None) -> list[dict]:
        """Pinned first, then most recent. ``q`` searches titles and message text (SPEC §20.5)."""
        cols = "thread_id,title,created_at,updated_at,pinned,source,project_id"
        order = "ORDER BY pinned DESC, updated_at DESC, created_at DESC, rowid DESC"
        q = (q or "").strip()
        if not q:
            rows = self.db.query(f"SELECT {cols} FROM threads {order}")
        else:
            self._backfill_search()
            like = "%" + q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            rows = self.db.query(f"SELECT {cols} FROM threads WHERE lower(coalesce(title,'')) LIKE ? ESCAPE '\\' "
                                 f"OR lower(coalesce(search_text,'')) LIKE ? ESCAPE '\\' {order}", (like, like))
        for r in rows:
            r["pinned"] = bool(r["pinned"])
        return rows

    def update_thread(self, tid: str, pinned: bool | None = None, title: str | None = None,
                      project_id: str | None = None) -> dict:
        """``project_id``: a project id to move the chat into it, or "" to take it out (SPEC §33.1)."""
        if not self.db.one("SELECT 1 AS x FROM threads WHERE thread_id=?", (tid,)):
            raise NotFound(f"Thread {tid} not found")
        if project_id is not None and self.projects is not None:
            self.projects.set_thread(tid, project_id or None)
        if pinned is not None:
            self.db.execute("UPDATE threads SET pinned=? WHERE thread_id=?", (int(bool(pinned)), tid))
        if title is not None and title.strip():
            self.db.execute("UPDATE threads SET title=? WHERE thread_id=?", (title.strip()[:120], tid))
        row = self.db.one("SELECT thread_id,title,created_at,updated_at,pinned,source,project_id FROM threads "
                          "WHERE thread_id=?", (tid,))
        row["pinned"] = bool(row["pinned"])
        return row

    def _append_search(self, tid: str, text: str) -> None:
        if text and text.strip():
            if self.db.one("SELECT 1 AS x FROM threads WHERE thread_id=? AND search_text IS NULL", (tid,)):
                self._backfill_one(tid)  # a pre-v1.5 thread: keep its older messages searchable
            self.db.execute("UPDATE threads SET search_text=substr(coalesce(search_text,'') || char(10) || ?, -65536) "
                            "WHERE thread_id=?", (text.strip()[:8000], tid))

    def _backfill_one(self, tid: str) -> None:
        parts = []
        try:
            for m in self.get_thread(tid)["messages"]:
                if m["role"] in ("user", "assistant") and isinstance(m.get("content"), str):
                    parts.append(m["content"])
        except Exception:
            log.debug("backfill failed for %s", tid, exc_info=True)
        self.db.execute("UPDATE threads SET search_text=? WHERE thread_id=?", ("\n".join(parts)[-65536:], tid))

    def _backfill_search(self) -> None:
        """Threads from before v1.5 have no search text yet: build it once from their checkpoints."""
        for r in self.db.query("SELECT thread_id FROM threads WHERE search_text IS NULL"):
            self._backfill_one(r["thread_id"])

    def delete_thread(self, tid: str) -> None:
        self.db.execute("DELETE FROM threads WHERE thread_id=?", (tid,))
        self.db.execute("DELETE FROM pii_vault WHERE thread_id=?", (tid,))
        self.db.execute("DELETE FROM pii_exempt WHERE thread_id=?", (tid,))
        try:
            self.checkpointer.delete_thread(tid)
        except Exception:
            log.exception("could not delete checkpoints for %s", tid)

    def _ensure_thread(self, tid: str, first_message: str) -> None:
        row = self.db.one("SELECT title FROM threads WHERE thread_id=?", (tid,))
        title = first_message.strip().splitlines()[0][:60] if first_message.strip() else "New chat"
        if not row:
            now = now_iso()
            self.db.execute("INSERT INTO threads(thread_id,title,created_at,updated_at) VALUES (?,?,?,?)",
                            (tid, title, now, now))
        elif row["title"] in ("New chat", None, ""):
            self.db.execute("UPDATE threads SET title=?, updated_at=? WHERE thread_id=?", (title, now_iso(), tid))
        else:
            self.db.execute("UPDATE threads SET updated_at=? WHERE thread_id=?", (now_iso(), tid))

    def _config(self, tid: str, **extra) -> dict:
        return {"configurable": {"thread_id": tid, **extra}, "recursion_limit": 200}

    def _graph(self, deps: AgentDeps | None = None):
        return build_graph(deps or self._deps(None, set()), self.checkpointer)

    def get_thread(self, tid: str) -> dict:
        row = self.db.one("SELECT * FROM threads WHERE thread_id=?", (tid,))
        if not row:
            raise NotFound(f"Thread {tid} not found")
        state = self._graph().get_state(self._config(tid))
        msgs = []
        for m in (state.values or {}).get("messages", []):
            if isinstance(m, HumanMessage):
                if (m.additional_kwargs or {}).get("internal"):
                    continue  # plan step instructions (SPEC §31.1) are not shown
                msgs.append({"role": "user", "content": m.additional_kwargs.get("display", m.content),
                             "context_files": m.additional_kwargs.get("context_files", [])})
            elif isinstance(m, AIMessage):
                step_note = (m.additional_kwargs or {}).get("plan_step")
                content = strip_think(m.content) if isinstance(m.content, str) else m.content
                msgs.append({"role": "assistant", "content": "" if step_note else content,
                             "tool_calls": [{"id": c["id"], "name": c["name"], "args": c["args"]}
                                            for c in m.tool_calls]})
            elif isinstance(m, ToolMessage):
                msgs.append({"role": "tool", "content": m.content, "tool_call_id": m.tool_call_id, "name": m.name})
        pending = None
        if state.next and GATED in state.next:
            pending = self._approval_payload(tid, state)
        checklist = planning.public_steps((state.values or {}).get("checklist") or [])
        plan_review = self._plan_review_payload(tid, state) if state.next and REVIEW in state.next else None
        suggestions = self.projects.suggestions(thread_id=tid) if self.projects is not None else []
        return {**row, "messages": msgs, "pending_approval": pending, "checklist": checklist,
                "pending_plan": plan_review, "memory_suggestions": suggestions}

    # ------------------------------------------------------------------
    # dependencies per run
    # ------------------------------------------------------------------
    def _escalation(self, tid: str | None):
        """Opt-in (SPEC §31.1): in local mode with a cloud key, a step that failed its check twice may retry on the
        online model — always through the privacy guard, whatever the guard mode for normal cloud chats."""
        if not self.settings.get("agent.escalate_to_cloud") or self.settings.get("llm.mode", "local") != "local" \
                or self.llm_override is not None:
            return None
        provider = self.settings.get("llm.cloud.provider")
        if not provider or not self.settings.api_key(provider):
            return None

        def model():
            cfg = pii.settings_of(self.settings)
            guard = pii.Guard(self._vault(tid), cfg["contacts"], cfg["allowed_email_domains"]) if tid else None
            m = router.get_chat_model(self.settings, self.llama, mode="cloud")
            return pii.GuardedModel(m, guard) if guard is not None else m

        return model

    def _deps(self, handle: RunHandle | None, groups: set[str] | None, prompt: str = "",
              gate_tier2: bool | None = None, guard: pii.Guard | None = None, unattended: bool = False,
              style: str | None = None, blocked: set[str] | None = None) -> AgentDeps:
        def llm():
            model = self.llm_override() if self.llm_override else \
                router.get_chat_model(self.settings, self.llama, answer_style=style)
            # cloud mode: mask sensitive values before anything leaves the PC (SPEC §22.1)
            return pii.GuardedModel(model, guard) if guard is not None else model

        def cloud_llm(model_name: str | None = None):
            """The online model for ask_online_for_code (SPEC §38.2), even in local mode."""
            if self.llm_override is not None:
                return self.llm_override()
            m = router.get_chat_model(self.settings, self.llama, mode="cloud", streaming=False)
            if model_name:
                m = m.model_copy(update={"model_name": model_name}) if hasattr(m, "model_copy") else m
            return m

        def make_ctx(call_id: str | None) -> ToolContext:
            # extras["llm"]: tools that need the model themselves (batch_process_folder, SPEC §21.1)
            return ToolContext(sandbox=self.sandbox, backup=self.backup, settings=self.settings,
                               run_id=handle.run_id if handle else None, thread_id=handle.thread_id if handle else None,
                               call_id=call_id, cancel=handle.cancel if handle else None,
                               progress_cb=self._progress_cb(call_id), extras={"llm": llm, "cloud_llm": cloud_llm,
                                       "blocked_groups": sorted(blocked or ())})

        return AgentDeps(llm=llm, tools=available_specs(groups), make_ctx=make_ctx, system_prompt=prompt,
                         max_iterations=int(self.settings.get("llm.max_tool_iterations", 15)),
                         gate_tier2=bool(self.settings.get("hitl.tier2_requires_approval"))
                         if gate_tier2 is None else gate_tier2,
                         is_cancelled=(lambda: handle.cancel.is_set()) if handle else (lambda: False),
                         extra={"unattended": unattended, **self._file_memory(handle.thread_id if handle else None),
                                "copy_first": handle.copy_first if handle else True,
                                "result_chars": LOCAL_RESULT_CHARS if self.settings.get("llm.mode") == "local"
                                else MODEL_RESULT_CHARS},
                         preview_mode=str(self.settings.get("agent.preview_plan", "risky")),
                         escalate=self._escalation(handle.thread_id if handle else None))

    def _file_memory(self, tid: str | None) -> dict:
        """Copy-first memory for a chat (SPEC §41.3): earlier copy/original answers and the files it created.
        Read fresh at every model turn, so a file made earlier in the same run counts as Star Desk's own."""
        if not tid:
            return {}

        def load() -> copyfirst.Memory:
            mem = copyfirst.Memory.empty()
            for r in self.db.query("SELECT path_key, choice, copy_path FROM file_choices WHERE thread_id=?", (tid,)):
                mem.choices[r["path_key"]] = (r["choice"], r["copy_path"])
            for r in self.db.query("SELECT f.path FROM op_files f JOIN operations o ON o.op_id=f.op_id "
                                   "WHERE o.thread_id=? AND f.action='created' AND o.undone_at IS NULL", (tid,)):
                mem.own.add(copyfirst.path_key(r["path"]))
            return mem

        def remember(original: str, choice: str, copy: str | None) -> None:
            self.db.execute("INSERT OR REPLACE INTO file_choices(thread_id,path_key,path,choice,copy_path,created_at)"
                            " VALUES (?,?,?,?,?,?)", (tid, copyfirst.path_key(original), original, choice, copy,
                                                     now_iso()))

        return {"files": load, "remember_file": remember}

    def _progress_cb(self, call_id):
        def cb(message: str, pct: float | None) -> None:
            try:
                from langgraph.config import get_stream_writer

                get_stream_writer()({"type": "tool.progress", "call_id": call_id, "message": message, "pct": pct})
            except Exception:
                pass

        return cb

    def _context_info(self, files: list[str]) -> list[dict]:
        out = []
        for f in files[:20]:
            p = self.sandbox.resolve(f, must_exist=True)
            info = ""
            try:
                ext = p.suffix.lower()
                if p.is_dir():
                    info = "folder"
                elif ext in (".xlsx", ".xlsm"):
                    from tools.excel import sheet_names

                    info = f"Excel, sheets: {', '.join(sheet_names(p)[:8])}"
                elif ext == ".pdf":
                    from tools import pdfkit

                    info = f"PDF, {pdfkit.page_count(p)} page(s)"
                elif ext in (".docx", ".dotx"):
                    from tools.word import read_docx

                    w = read_docx(p, 4000)
                    info = f"Word, {len(w['headings'])} heading(s), {w['tables']} table(s)" + (
                        f", placeholders: {', '.join(w['placeholders'][:12])}" if w["placeholders"] else "")
                elif ext in (".pptx", ".potx"):
                    from tools.ppt import read_pptx

                    info = f"PowerPoint, {read_pptx(p, 2000)['count']} slide(s)"
                elif ext == ".zip":
                    import zipfile

                    with zipfile.ZipFile(p) as zf:
                        info = f"Zip archive, {len(zf.infolist())} entries"
                elif ext in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"):
                    info = "image (use pdf_extract_text for OCR)"
                else:
                    info = f"{p.stat().st_size:,} bytes"
            except Exception:
                pass
            out.append({"path": str(p), "info": info})
        return out

    def _select(self, text: str, context_paths: list[str], previous: list[str],
                live: dict | None = None) -> set[str] | None:
        """Tool groups for a turn (None = every available tool, used in cloud mode)."""
        if self.settings.get("llm.mode") == "cloud":
            return None
        from tools.mcp_client import routing_groups

        sel = select_tools(text, context_paths, previous,
                           budget_tokens=int(self.settings.get("llm.tool_schema_budget_tokens", 3600) or 3600),
                           live=live, routing=routing_groups())
        log.info("tool groups %s (~%d schema tokens%s)", sorted(sel.groups), sel.est_tokens,
                 f", dropped {sel.dropped}" if sel.dropped else "")
        return sel.groups

    def _turn_opts(self, tid: str, graph_input: dict | None) -> dict:
        """The chat-box options of the turn being run: the new message's, else (a resume) the last one's."""
        for m in (graph_input or {}).get("messages") or []:
            if isinstance(m, HumanMessage) and not (m.additional_kwargs or {}).get("internal"):
                return m.additional_kwargs or {}
        return self._last_kwargs(tid)

    def _last_kwargs(self, tid: str) -> dict:
        try:
            state = self._graph().get_state(self._config(tid))
        except Exception:
            return {}
        for m in reversed((state.values or {}).get("messages", []) if state else []):
            if isinstance(m, HumanMessage) and not (m.additional_kwargs or {}).get("internal"):
                return m.additional_kwargs or {}
        return {}

    def _last_turn(self, tid: str) -> tuple[list[str], list[str]]:
        """(tool groups, attached files) of the latest user message in a thread."""
        kw = self._last_kwargs(tid)
        return list(kw.get("tool_groups") or []), list(kw.get("context_files") or [])

    def _resume_scope(self, tid: str) -> tuple[set[str] | None, list[dict]]:
        groups, files = self._last_turn(tid)
        sel = None if self.settings.get("llm.mode") == "cloud" or not groups else set(groups)
        context = []
        try:
            context = self._context_info([f for f in files if Path(f).exists()])
        except Exception:
            pass
        return sel, context

    def _project(self, tid: str | None) -> dict | None:
        if self.projects is None or not tid:
            return None
        try:
            return self.projects.for_thread(tid)
        except Exception:
            log.exception("project unavailable")
            return None

    def _prompt(self, context: list[dict], groups: set[str] | None = None, live: dict | None = None,
                tid: str | None = None, style: str | None = None) -> str:
        bridge = outlook_mod.BRIDGE
        ok = bridge.available()
        reason = None if ok else (bridge.status().get("reason") if bridge.enabled else "disabled by user")
        model = (self.llama.model_file or "").lower()
        qwen3 = self.settings.get("llm.mode") == "local" and "qwen3" in model
        notes = None
        if self.memory is not None:
            try:
                notes = self.memory.prompt_notes(self.settings.workspaces())
            except Exception:
                log.exception("workspace notes unavailable")
        project = self._project(tid)
        block = self.projects.prompt_block(project) if project is not None else ""
        return system_prompt(self.settings.workspaces(), context, ok, reason, qwen3, groups, live, notes,
                             project_block=block, style=style)

    # ------------------------------------------------------------------
    # refreshable outputs (SPEC §23.4)
    # ------------------------------------------------------------------
    @staticmethod
    def _path_key(path: str) -> str:
        import os

        try:
            p = str(Path(path).expanduser().resolve())
        except OSError:
            p = str(path)
        return os.path.normcase(os.path.normpath(p))

    def _record_outputs(self, tid: str, outputs: list[str], state) -> None:
        """Remember which prompt produced each output file, so the preview can offer ↻ Refresh."""
        human = next((m for m in reversed((state.values or {}).get("messages", []))
                      if isinstance(m, HumanMessage) and not (m.additional_kwargs or {}).get("internal")), None)
        if human is None or not isinstance(human.content, str):
            return
        kw = human.additional_kwargs or {}
        prompt = kw.get("refresh_of") or human.content
        display = kw.get("refresh_display") or kw.get("display") or human.content
        ctx_json = json.dumps(kw.get("context_files") or [])
        for o in outputs:
            self.db.execute("INSERT OR REPLACE INTO outputs(path_key,path,thread_id,prompt,display,context_json,"
                            "created_at) VALUES (?,?,?,?,?,?,?)",
                            (self._path_key(o), o, tid, prompt, display, ctx_json, now_iso()))

    def output_origin(self, path: str) -> dict:
        r = self.db.one("SELECT * FROM outputs WHERE path_key=?", (self._path_key(path),))
        if not r or not self.db.one("SELECT 1 AS x FROM threads WHERE thread_id=?", (r["thread_id"],)):
            raise NotFound("No Star Desk run is known to have created this file")
        return {"path": r["path"], "thread_id": r["thread_id"], "display": r["display"], "created_at": r["created_at"]}

    def stream_refresh(self, path: str) -> tuple[str, Iterator[str]]:
        """Run the prompt that produced ``path`` again on its thread, against the current files.
        Replacing the existing file is an overwrite, so it waits for Tier 3 approval as usual."""
        r = self.db.one("SELECT * FROM outputs WHERE path_key=?", (self._path_key(path),))
        if not r:
            raise NotFound("No Star Desk run is known to have created this file")
        self.sandbox.resolve(r["path"])  # still inside an approved workspace
        tid = r["thread_id"]
        if not self.db.one("SELECT 1 AS x FROM threads WHERE thread_id=?", (tid,)):
            raise NotFound("The chat that created this file was deleted")
        name = Path(r["path"]).name
        message = (r["prompt"] + f"\n\nRefresh: do this again with the current files in the workspace and save the "
                   f"result to {r['path']} (replace the old version).")
        try:
            ctx_files = [f for f in json.loads(r["context_json"] or "[]") if Path(f).exists()]
        except ValueError:
            ctx_files = []
        display = f"↻ Refresh {name}"
        gen = self.stream_chat(tid, message, ctx_files, display=display,
                               _extra_kwargs={"refresh_of": r["prompt"], "refresh_display": r["display"]})
        return tid, gen

    # ------------------------------------------------------------------
    # PII guard (cloud mode only, SPEC §22.1)
    # ------------------------------------------------------------------
    def _vault(self, tid: str) -> pii.Vault:
        entries = {r["placeholder"]: (r["category"], r["value"])
                   for r in self.db.query("SELECT placeholder, category, value FROM pii_vault WHERE thread_id=?",
                                          (tid,))}
        exempt = [r["value"] for r in self.db.query("SELECT value FROM pii_exempt WHERE thread_id=?", (tid,))]

        def persist(ph: str, cat: str, value: str) -> None:
            self.db.execute("INSERT OR REPLACE INTO pii_vault(thread_id,placeholder,category,value) VALUES (?,?,?,?)",
                            (tid, ph, cat, value))

        def persist_exempt(value: str) -> None:
            self.db.execute("INSERT OR IGNORE INTO pii_exempt(thread_id,value) VALUES (?,?)", (tid, value))

        return pii.Vault(entries, exempt, persist, persist_exempt)

    def _guard(self, tid: str) -> pii.Guard | None:
        if not pii.active(self.settings):
            return None
        cfg = pii.settings_of(self.settings)
        return pii.Guard(self._vault(tid), cfg["contacts"], cfg["allowed_email_domains"])

    def pii_scan(self, text: str) -> list[pii.Finding]:
        cfg = pii.settings_of(self.settings)
        return pii.detect(text, cfg["contacts"], cfg["allowed_email_domains"])

    def _pii_review(self, tid: str, findings: list[pii.Finding]) -> Iterator[str]:
        """Warn mode: stop before anything is sent and let the user choose Mask & Send / Send Anyway / Cancel."""
        c = pii.counts(findings)
        data = {"run_id": None, "thread_id": tid, "seq": 1, "items": pii.labels(c), "total": sum(c.values())}
        yield sse("pii.review", data)
        yield sse("run.completed", {"run_id": None, "thread_id": tid, "seq": 2, "pii_review": True})

    # ------------------------------------------------------------------
    # approvals
    # ------------------------------------------------------------------
    def _approval_id(self, state) -> str:
        cp = (state.config or {}).get("configurable", {}).get("checkpoint_id", "")
        return "ap_" + hashlib.sha1(cp.encode()).hexdigest()[:12]

    def _approval_payload(self, tid: str, state) -> dict:
        ctx = ToolContext(sandbox=self.sandbox, backup=self.backup, settings=self.settings, thread_id=tid)
        actions = []
        for p in (state.values or {}).get("pending", []):
            c = Classified(p["id"], p["name"], p["args"], p["tier"], p["risk"], p.get("error"))
            a = describe_call(ctx, c)
            fc = p.get("file_choice")
            if fc:  # copy-first card: "Work on a copy" (default) or "Modify original" (SPEC §41.3)
                a["file_choice"] = {"path": fc["original"], "name": Path(fc["original"]).name,
                                    "copy_path": fc["copy"], "copy_name": Path(fc["copy"]).name, "default": "copy"}
            actions.append(a)
        tier = max((a["tier"] for a in actions), default=3)
        return {"approval_id": self._approval_id(state), "thread_id": tid, "tier": tier, "actions": actions}

    def _plan_review_payload(self, tid: str, state) -> dict:
        checklist = (state.values or {}).get("checklist") or []
        risky = [s["id"] for s in checklist if s.get("effect") in planning.RISKY]
        return {"review_id": self._approval_id(state), "thread_id": tid, "steps": planning.public_steps(checklist),
                "risky": risky}

    def stream_plan_decision(self, tid: str, review_id: str, decision: str,
                             steps: list[dict] | None = None) -> Iterator[str]:
        """Whole-task preview (SPEC §31.3): run the plan (optionally edited: titles changed, steps dropped or
        reordered) or cancel it. Per-step Tier 3 approvals still apply while it runs."""
        self._check_idle(tid)
        graph = self._graph()
        config = self._config(tid)
        state = graph.get_state(config)
        if not (state.next and REVIEW in state.next):
            raise Conflict("There is no plan waiting for your review in this chat")
        if review_id != self._approval_id(state):
            raise Conflict("This plan is out of date. Reload the chat.")
        if decision == "cancel":
            graph.update_state(config, {"plan_cancelled": True})
        elif decision == "run":
            current = {s["id"]: s for s in (state.values or {}).get("checklist") or []}
            new = []
            for s in steps if steps is not None else list(current.values()):
                if not isinstance(s, dict):
                    continue
                title = str(s.get("title") or "").strip()
                if not title:
                    continue
                base = current.get(str(s.get("id") or ""), {})
                effect = base.get("effect") if base and title == base.get("title") else planning.infer_effect(title)
                new.append({"title": title, "effect": effect, "target": base.get("target", "") if base else ""})
            checklist = planning.make_checklist(new)
            if not checklist:
                raise ValidationFailed("Keep at least one step, or cancel the plan")
            graph.update_state(config, {"checklist": checklist, "plan_cancelled": False})
        else:
            raise ValidationFailed("decision must be 'run' or 'cancel'")
        groups, context = self._resume_scope(tid)
        return self._run(tid, None, groups, context, live=self._last_kwargs(tid).get("live_office"))

    # ------------------------------------------------------------------
    # running
    # ------------------------------------------------------------------
    def _sleeping(self) -> bool:
        return self.settings.get("llm.mode", "local") == "local" and self.llama.state == "sleeping"

    def wake_model(self, emit: Callable[[str, dict], None]) -> None:
        """Load the idle-unloaded local model again, telling the UI why the answer takes a moment (SPEC §27.3)."""
        if self.llm_override or not self._sleeping():
            return
        emit("status", {"message": "Waking up local AI model…"})
        self.llama.wake()

    def _check_idle(self, tid: str) -> None:
        with self._lock:
            if tid in self.active:
                raise Conflict("This chat is still working. Wait for it to finish or press Stop.")

    def _repair(self, graph, config: dict, reason: str) -> None:
        """Close dangling tool calls (pending approval or cancelled run) so a new message can be processed."""
        state = graph.get_state(config)
        if not state.next:
            return
        if REVIEW in state.next:  # a plan waiting for review is dropped (SPEC §31.3)
            checklist = [{**s, "status": "skipped"} for s in (state.values or {}).get("checklist") or []]
            graph.update_state(config, {"phase": None, "checklist": checklist}, as_node=REVIEW)
            return
        pending = (state.values or {}).get("pending") or []
        msgs = [ToolMessage(content=json.dumps({"ok": False, "summary": reason}), tool_call_id=p["id"], name=p["name"],
                            status="error") for p in pending]
        node = state.next[0] if state.next[0] in (GATED, "tools_auto") else None
        if node:
            graph.update_state(config, {"messages": msgs, "pending": []}, as_node=node)

    def stream_chat(self, tid: str, message: str, context_files: list[str] | None = None,
                    live_office_context: dict | None = None, display: str | None = None,
                    auto_tier2: bool = False, source: str | None = None,
                    pii_decision: str | None = None, _extra_kwargs: dict | None = None,
                    checklist: list[str] | None = None, web: bool | None = None, copy_first: bool = True,
                    answer_style: str | None = None, visual_mode: bool | None = None) -> Iterator[str]:
        """``display``: what the chat shows as the user's message (skills show '▶ <name>', SPEC §15.7).
        ``auto_tier2``: run Tier 2 without asking even if the setting says ask (scheduled runs, SPEC §20.1);
        Tier 3 always waits for the user. ``source``: chat | skill | schedule (stored on the thread).
        ``pii_decision``: the answer to a ``pii.review`` event — mask | send (cloud mode, SPEC §22.1).
        ``checklist``: a skill's steps; with plan mode on they become the plan (SPEC §31.1).
        ``web``: the chat box's 🌐 Web toggle — False keeps every web tool out of this turn (SPEC §39.1).
        ``answer_style``: short | normal | deep (SPEC §39.2).
        ``visual_mode``: the chat box's Visual toggle — True offers the visual browser / app tools this turn
        (SPEC §42); otherwise they stay out."""
        if not message or not message.strip():
            raise ValidationFailed("Message is empty")
        if answer_style not in (None,) + ANSWER_STYLES:
            raise ValidationFailed("answer_style must be 'short', 'normal' or 'deep'")
        if web is not None and not isinstance(web, bool):
            raise ValidationFailed("web must be true or false")
        if visual_mode is not None and not isinstance(visual_mode, bool):
            raise ValidationFailed("visual must be true or false")
        if pii_decision not in (None, "mask", "send"):
            raise ValidationFailed("pii_decision must be 'mask' or 'send'")
        self._check_idle(tid)
        context = self._context_info(context_files or [])
        if not self.llm_override and not self._sleeping():
            router.endpoint(self.settings, self.llama)  # fail fast if no model (a sleeping one wakes in the run)
        if pii.active(self.settings):
            scan = "\n".join([message] + [f"{c['path']} {c['info']}" for c in context])
            findings = self.pii_scan(scan)
            if findings:
                warn = pii.settings_of(self.settings)["mode"] == "warn"
                if warn and pii_decision is None and not auto_tier2:  # scheduled runs: nobody to ask, so mask
                    return self._pii_review(tid, findings)
                if warn and pii_decision == "send":
                    self._vault(tid).allow(f.value for f in findings)
                if warn and pii_decision in ("send", "mask"):
                    self._ensure_thread(tid, display or message)
                    if source:
                        self.db.execute("UPDATE threads SET source=coalesce(source, ?) WHERE thread_id=?", (source, tid))
                    self._audit_pii(tid, None, "approved" if pii_decision == "send" else "edited",
                                    pii.labels(_count(findings)), len(findings))
        self._ensure_thread(tid, display or message)
        if source:
            self.db.execute("UPDATE threads SET source=coalesce(source, ?) WHERE thread_id=?", (source, tid))
        self._append_search(tid, display or message)
        text = message
        if context:
            text = message + "\n\n(Attached files: " + "; ".join(c["path"] for c in context) + ")"
        previous, _ = self._last_turn(tid)
        live = _clean_live(live_office_context)
        project = self._project(tid)
        ref_paths = [f["path"] for f in project["files"] if f["exists"]] if project else []
        groups = self._select(message, [c["path"] for c in context] + ref_paths, previous, live)
        if groups is not None and project is not None:
            groups = set(groups) | {"project"}
        if web is False and groups is not None:
            groups = set(groups) - {"web"}
        if visual_mode and groups is not None:
            groups = set(groups) | set(visual.GROUPS)
        kwargs = {"display": display or message, "context_files": [c["path"] for c in context],
                  "tool_groups": sorted(groups) if groups else []}
        if web is not None:
            kwargs["web"] = web
        if visual_mode:
            kwargs["visual"] = True
        if answer_style:
            kwargs["answer_style"] = answer_style
        if live:
            kwargs["live_office"] = live
        kwargs.update(_extra_kwargs or {})
        human = HumanMessage(content=text, additional_kwargs=kwargs)
        graph_input = {"messages": [human], "pending": [], "iteration": 0, "plan_request": self._plan_request(
            message, checklist), "checklist": [], "phase": None, "step": 0, "escalated": False,
            "plan_cancelled": False}
        return self._run(tid, graph_input, groups, context,
                         repair="The user sent a new message instead of answering this request.", live=live,
                         gate_tier2=False if auto_tier2 else None, unattended=auto_tier2, copy_first=copy_first)

    def _plan_request(self, message: str, checklist: list[str] | None) -> dict | None:
        """Plan → do → check (SPEC §31.1): skills with 2+ steps use their own steps; chat messages are planned
        when they look multi-step ('auto', default) or always; 'off' keeps the single-loop behaviour."""
        mode = self.settings.get("agent.plan_mode", "auto")
        if mode == "off":
            return None
        steps = [s for s in (checklist or []) if str(s).strip()]
        if len(steps) >= 2:
            return {"steps": steps[:planning.MAX_STEPS], "text": message}
        if checklist is not None:
            return None  # a one-step skill
        if mode == "always" or planning.is_multi_step(message):
            return {"text": message}
        return None

    def stream_approve(self, tid: str, approval_id: str, decision: str, edited_args: dict | None = None,
                       comment: str | None = None, file_choices: dict | None = None) -> Iterator[str]:
        self._check_idle(tid)
        graph = self._graph()
        config = self._config(tid)
        state = graph.get_state(config)
        if not (state.next and GATED in state.next):
            raise Conflict("There is no pending approval for this chat")
        if approval_id != self._approval_id(state):
            raise Conflict("This approval is out of date. Reload the chat.")
        pending = state.values.get("pending") or []
        if decision == "approve":
            ids = {p["id"] for p in pending}
            overrides = {k: v for k, v in (edited_args or {}).items() if k in ids and isinstance(v, dict)}
            choices = {k: ("original" if v == "original" else "copy")
                       for k, v in (file_choices or {}).items() if k in ids}
            groups, context = self._resume_scope(tid)
            return self._run(tid, None, groups, context, approved=True, overrides=overrides,
                             live=self._last_kwargs(tid).get("live_office"),
                             approved_ids=ids - set(overrides), edited_ids=set(overrides), file_choices=choices)
        if decision != "reject":
            raise ValidationFailed("decision must be 'approve' or 'reject'")
        note = "User rejected this action" + (f": {comment}" if comment else "") + \
               ". Do not retry it. Continue with any remaining steps or ask the user how to proceed."
        msgs = [ToolMessage(content=json.dumps({"ok": False, "summary": note}), tool_call_id=p["id"], name=p["name"],
                            status="error") for p in pending]
        graph.update_state(config, {"messages": msgs, "pending": []}, as_node=GATED)
        rejected = [{"call_id": p["id"], "tool": p["name"], "tier": p.get("tier"), "args": p.get("args")}
                    for p in pending]
        groups, context = self._resume_scope(tid)
        return self._run(tid, None, groups, context, rejected=rejected, live=self._last_kwargs(tid).get("live_office"))

    def cancel(self, tid: str) -> bool:
        h = self.active.get(tid)
        if h:
            h.cancel.set()
            return True
        return False

    def _run(self, tid: str, graph_input: dict | None, groups: set[str] | None, context: list[dict], *,
             approved: bool = False, overrides: dict | None = None, rejected: list[dict] | None = None,
             repair: str | None = None, live: dict | None = None, gate_tier2: bool | None = None,
             approved_ids: set | None = None, edited_ids: set | None = None,
             unattended: bool | None = None, file_choices: dict | None = None,
             copy_first: bool = True) -> Iterator[str]:
        handle = RunHandle("run_" + uuid.uuid4().hex[:10], tid, approved_ids=approved_ids or set(),
                           edited_ids=edited_ids or set(), file_choices=file_choices or {}, copy_first=copy_first)
        with self._lock:
            if tid in self.active:
                raise Conflict("This chat is still working.")
            self.active[tid] = handle
        q: queue.Queue = queue.Queue()
        seq = [0]

        def emit(event: str, data: dict) -> None:
            seq[0] += 1
            q.put(sse(event, {"run_id": handle.run_id, "thread_id": tid, "seq": seq[0], **data}))

        def worker() -> None:
            try:
                self.wake_model(emit)
                with self.llama.use():
                    self._work(handle, graph_input, groups, context, approved, overrides or {}, rejected or [],
                               repair, emit, live, gate_tier2,
                               self._source(tid) in UNATTENDED if unattended is None else unattended)
            except CoworkError as e:
                if handle.rec:
                    handle.rec.finish("error", error_trace=f"{e.code}: {e.message}")
                handle.outcome = {"status": "error", "code": e.code, "message": e.message}
                emit("error", {"code": e.code, "message": e.message, "recoverable": True})
            except Exception as e:  # LLM/network errors etc.
                log.exception("run failed", extra={"run_id": handle.run_id, "thread_id": tid, "error_code": "RUN_FAILED"})
                err = router.wrap_llm_error(e)
                if handle.rec:
                    import traceback

                    handle.rec.finish("error", error_trace=f"{err.code}: {err.message}\n\n{traceback.format_exc()[-6000:]}")
                handle.outcome = {"status": "error", "code": err.code, "message": err.message}
                emit("error", {"code": err.code, "message": err.message, "recoverable": True})
            finally:
                with self._lock:
                    self.active.pop(tid, None)
                visual.release(f"thread:{tid}")  # the badge goes away; the visual browser stays open
                for fn in self.run_listeners:
                    try:
                        fn(tid, dict(handle.outcome or {"status": "error"}))
                    except Exception:
                        log.exception("run listener failed")
                q.put(None)

        threading.Thread(target=worker, name=f"agent-{handle.run_id}", daemon=True).start()

        def gen() -> Iterator[str]:
            while True:
                try:
                    item = q.get(timeout=HEARTBEAT_S)
                except queue.Empty:
                    yield ": ping\n\n"
                    continue
                if item is None:
                    return
                yield item

        return gen()

    def _work(self, handle: RunHandle, graph_input, groups, context, approved, overrides, rejected, repair, emit,
              live=None, gate_tier2: bool | None = None, unattended: bool = False):
        tid = handle.thread_id
        desc = router.describe(self.settings, self.llama)
        emit("run.started", {"model": desc.get("model"), "mode": desc.get("mode")})
        source = self._source(tid)
        rec = handle.rec = self.metrics.recorder(handle.run_id, tid, source, desc.get("model"), desc.get("mode"),
                                                 llama_pid=lambda: self.llama.proc.pid if self.llama.proc else None)
        rec.add("run.started", model=desc.get("model"), mode=desc.get("mode"), resumed=graph_input is None)
        calls: dict[str, dict] = {}

        def audit_tool(cid: str, tool: str, ok: bool, summary: str, latency: int | None, approval: str,
                       tier=None, args=None) -> None:
            c = calls.get(cid, {})
            spec = REGISTRY.get(tool)
            is_mcp = tool.startswith("mcp_") or (spec is not None and spec.group.startswith("mcp:"))
            self.audit.record(tool=tool, run_id=handle.run_id, thread_id=tid, source="mcp" if is_mcp else source,
                              llm_mode=desc.get("mode"), model=desc.get("model"), tier=tier or c.get("tier"),
                              paths=target_paths(args if args is not None else c.get("args")),
                              approval_status=approval, ok=ok, error_code=None if ok else error_code_for(summary),
                              duration_ms=latency, summary=summary)
        guard = self._guard(tid)
        opts = self._turn_opts(tid, graph_input)
        blocked = {"web"} if opts.get("web") is False else set()
        if not opts.get("visual") or source in NO_VISUAL_SOURCES or not self.settings.get("visual.enabled", True):
            blocked |= set(visual.GROUPS)  # visual control only when the chat box's Visual toggle is on
        if blocked and groups is None:
            groups = {sp.group for sp in available_specs(None)} - blocked
        style = opts.get("answer_style")
        deps = self._deps(handle, groups, self._prompt(context, groups, live, tid, style), gate_tier2, guard,
                          unattended, style=style, blocked=blocked)
        graph = self._graph(deps)
        config = self._config(tid, approved=approved, overrides=overrides, file_choices=handle.file_choices)
        if graph_input is not None and repair:
            self._repair(graph, self._config(tid), repair)
        before = len((graph.get_state(self._config(tid)).values or {}).get("messages", []))
        plan: list[dict] = []
        outputs: list[str] = []

        def set_status(step_id: str, status: str) -> None:
            for s in plan:
                if s["id"] == step_id:
                    s["status"] = status
            emit("step.updated", {"step_id": step_id, "status": status})

        for r in rejected:
            audit_tool(r["call_id"], r["tool"], False, "Rejected by you", None, "rejected", r.get("tier"), r.get("args"))
            rec.add("tool.rejected", call_id=r["call_id"], tool=r["tool"])
            emit("tool.result", {"call_id": r["call_id"], "tool": r["tool"], "ok": False, "summary": "Rejected by you",
                                 "preview": None, "op_id": None, "outputs": []})
            emit("step.updated", {"step_id": r["call_id"], "status": "skipped"})
        dfilter = _DeltaFilter()
        unmasker = pii.StreamUnmasker(guard.vault) if guard else None
        cancelled = False
        phase = [(graph.get_state(self._config(tid)).values or {}).get("phase") if graph_input is None else None]
        for mode, chunk in graph.stream(graph_input, config, stream_mode=["messages", "custom"]):
            if handle.cancel.is_set():
                cancelled = True
                break
            if mode == "messages":
                msg, meta = chunk
                if meta.get("langgraph_node") != "agent" or phase[0] == "steps":
                    continue  # plan steps answer in one line each; only the final summary is streamed
                if isinstance(msg, (AIMessageChunk, AIMessage)) and isinstance(msg.content, str) and msg.content:
                    rec.streamed_chars += len(msg.content)
                    out = dfilter.push(meta.get("langgraph_step"), msg.content)
                    if out and unmasker:
                        out = unmasker.push(out)
                    if out:
                        emit("message.delta", {"text": out})
            elif mode == "custom" and isinstance(chunk, dict):
                kind = chunk.get("type")
                if kind == "checklist":
                    phase[0] = chunk.get("phase")
                    rec.add("checklist", phase=phase[0], steps=[(x["id"], x["status"]) for x in chunk["steps"]])
                    emit("checklist", {"steps": chunk["steps"], "phase": chunk.get("phase")})
                elif kind == "plan_add":
                    for s in chunk["steps"]:
                        plan.append({**s, "status": "pending"})
                    emit("plan", {"steps": [dict(s) for s in plan]})
                elif kind == "tool.call":
                    calls[chunk["call_id"]] = {"tier": chunk.get("tier"), "args": chunk.get("args")}
                    rec.tool_started(chunk["call_id"], chunk["tool"], chunk.get("tier"), chunk.get("summary"))
                    emit("tool.call", {k: v for k, v in chunk.items() if k != "type"})
                    set_status(chunk["call_id"], "running")
                elif kind == "tool.progress":
                    emit("tool.progress", {k: v for k, v in chunk.items() if k != "type"})
                elif kind == "tool.result":
                    cid = chunk["call_id"]
                    code = None if chunk["ok"] else error_code_for(chunk.get("summary"))
                    latency = rec.tool_finished(cid, chunk["tool"], chunk["ok"], chunk.get("summary"), code)
                    audit_tool(cid, chunk["tool"], chunk["ok"], chunk.get("summary") or "", latency,
                               "edited" if cid in handle.edited_ids else
                               "approved" if cid in handle.approved_ids else "auto")
                    emit("tool.result", {k: v for k, v in chunk.items() if k != "type"})
                    set_status(chunk["call_id"], "done" if chunk["ok"] else "failed")
                    for o in chunk.get("outputs") or []:
                        if o not in outputs:
                            outputs.append(o)
        state = graph.get_state(self._config(tid))

        def finish(status: str) -> None:
            usage_in = usage_out = 0
            seen = False
            for m in (state.values or {}).get("messages", [])[before:]:
                um = getattr(m, "usage_metadata", None) if isinstance(m, AIMessage) else None
                if um:
                    seen = True
                    usage_in += int(um.get("input_tokens") or 0)
                    usage_out += int(um.get("output_tokens") or 0)
            rec.finish(status, prompt_tokens=usage_in if seen else None, completion_tokens=usage_out if seen else None)
            handle.outcome = {"status": status, "outputs": [o for o in outputs if Path(o).exists()]}

        def masked_notice() -> None:  # sent after the answer so the streamed bubble stays one bubble
            if guard and guard.masked:
                emit("pii.masked", {"items": pii.labels(guard.masked), "total": sum(guard.masked.values())})
                self._audit_pii(tid, handle.run_id, "auto", pii.labels(guard.masked), sum(guard.masked.values()))

        if cancelled:
            self._repair(graph, self._config(tid), "Cancelled by user.")
            emit("message.final", {"text": "Stopped.", "outputs": outputs, "cancelled": True})
            masked_notice()
            finish("cancelled")
            emit("run.completed", {"cancelled": True})
            return
        if state.next and REVIEW in state.next:
            masked_notice()
            payload = self._plan_review_payload(tid, state)
            rec.add("plan.review", steps=len(payload["steps"]), risky=len(payload["risky"]))
            finish("paused")
            emit("plan.review", payload)
            emit("run.paused", {"reason": "plan_review"})
            return
        if state.next and GATED in state.next:
            masked_notice()
            made = [o for o in outputs if Path(o).exists()]
            if made:  # files made before the pause stay refreshable (Deliverables, SPEC §31.2)
                self._record_outputs(tid, made, state)
            payload = self._approval_payload(tid, state)
            rec.add("approval.required", tools=[a.get("tool") for a in payload["actions"]], tier=payload["tier"])
            finish("paused")
            emit("approval.required", payload)
            emit("run.paused", {"reason": "approval"})
            return
        final = ""
        for m in reversed(state.values.get("messages", [])):
            if isinstance(m, AIMessage):
                final = strip_think(m.content) if isinstance(m.content, str) else str(m.content)
                break
        outputs = [o for o in outputs if Path(o).exists()]
        if outputs:
            self._record_outputs(tid, outputs, state)
        self._append_search(tid, final)
        emit("message.final", {"text": final, "outputs": outputs})
        masked_notice()
        finish("completed")
        emit("run.completed", {})


def _clean_live(live: dict | None) -> dict | None:
    """Keep only the few short fields of the Live Office context the UI sends (it ends up in the prompt)."""
    if not isinstance(live, dict) or not live.get("app"):
        return None
    out = {}
    for k in ("app", "title", "label", "sheet", "selection", "slide", "detail"):
        v = live.get(k)
        if v is not None and isinstance(v, (str, int)):
            out[k] = str(v)[:200]
    return out if out.get("app") in ("excel", "powerpoint", "word", "outlook") else None


def _count(findings: list) -> dict:
    out: dict = {}
    for f in findings:
        out[f.category] = out.get(f.category, 0) + 1
    return out
