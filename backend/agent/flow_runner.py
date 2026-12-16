"""Runs a saved Flow step by step through the tool registry, with no LLM (SPEC §27.1–27.2).

Every step still goes through the sandbox (tools resolve paths themselves), undo backups (tools open their own
operations), the audit log (source ``flow``) and approvals: Tier 3 always pauses, Tier 2 pauses when the setting says
so, and any step marked ``require_approval`` (or a ``human_review`` step) pauses before it runs. While paused the SSE
stream stays open; the UI answers with ``decide()`` (approve | edit | stop). Only ``llm_prompt`` steps use the model,
so a flow without one never wakes a sleeping local model.

Visual flows (SPEC §42) replay their locked-in selectors on screen, in the same way: no model. A highlight-only dry
run outlines each target (and glides the mouse there) without clicking or typing, and skips every step that would
change anything else."""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from agent.service import HEARTBEAT_S, sse
from core import visual
from core.audit import error_code_for, target_paths
from core.errors import Conflict, NotFound, ValidationFailed
from core.flows import HUMAN_REVIEW, LLM_PROMPT, FlowError, render
from llm.router import strip_think
from tools.preview import text_preview
from tools.base import REGISTRY, ToolContext, ToolResult, classify_call, describe_call, execute_call, summarize_call

log = logging.getLogger(__name__)
APPROVAL_TIMEOUT_S = 24 * 3600


@dataclass
class FlowRun:
    run_id: str
    flow_id: str
    cancel: threading.Event = field(default_factory=threading.Event)
    decisions: queue.Queue = field(default_factory=queue.Queue)
    waiting: str | None = None  # approval_id while paused
    llm_calls: int = 0
    visual: dict | None = None  # visual flows: {"slow_mo", "highlight_only"}


class FlowRunner:
    def __init__(self, agent, store):
        self.agent, self.store = agent, store
        self.settings, self.sandbox, self.backup = agent.settings, agent.sandbox, agent.backup
        self.runs: dict[str, FlowRun] = {}
        self._lock = threading.Lock()
        self.llm_factory: Callable[[], Any] | None = None  # tests
        self.on_finished: Callable[[dict, dict], None] | None = None  # fn(flow, outcome) — team reporting (SPEC §36)

    # ---- control -------------------------------------------------------
    def decide(self, run_id: str, approval_id: str, decision: str, args: dict | None = None) -> None:
        run = self.runs.get(run_id)
        if run is None:
            raise NotFound("This flow run has finished")
        if decision not in ("approve", "edit", "stop"):
            raise ValidationFailed("decision must be approve, edit or stop")
        if not run.waiting or run.waiting != approval_id:
            raise Conflict("This approval is out of date")
        if decision == "edit" and not isinstance(args, dict):
            raise ValidationFailed("Edit needs the new arguments")
        run.waiting = None
        run.decisions.put((decision, args))

    def cancel(self, run_id: str) -> bool:
        run = self.runs.get(run_id)
        if not run:
            return False
        run.cancel.set()
        run.decisions.put(("stop", None))
        return True

    # ---- running -------------------------------------------------------
    def stream(self, fid: str, inputs: dict | None = None, dry_run: bool = False,
               highlight_only: bool = False, source: str = "user") -> tuple[str, Iterator[str]]:
        """``source``: who started the run — ``user`` (the flow editor, ▶ or "run the … flow" in the chat box) or an
        unattended starter (schedule, hot_folder, email_trigger, teams_chat). Visual flows run only for ``user``:
        nobody else is at the PC to watch the mouse or press Esc twice (SPEC §42.7)."""
        flow = self.store.get(fid)
        if flow.get("mode") == "visual" or highlight_only:
            if not self.settings.get("visual.enabled", True):
                raise ValidationFailed("Visual mode is turned off (Settings → Visual mode, or your IT policy), "
                                       "so Visual flows cannot run.")
            if source != "user" and not dry_run:
                raise ValidationFailed("Visual flows control the screen, so they only run when started by you at "
                                       "this PC — not from schedules, watched folders, email triggers or Teams.")
        values = self._inputs(flow, inputs or {})
        run = FlowRun("flow_" + uuid.uuid4().hex[:10], fid)
        if flow.get("mode") == "visual" or highlight_only:
            run.visual = {"slow_mo": (flow.get("visual") or {}).get("slow_mo", visual.DEFAULT_SLOW_MO),
                          "highlight_only": bool(highlight_only)}
        with self._lock:
            self.runs[run.run_id] = run
        q: queue.Queue = queue.Queue()
        seq = [0]
        outcome: dict = {"started": time.time()}

        def emit(event: str, data: dict) -> None:
            seq[0] += 1
            if event == "message.final":
                outcome.update(text=data.get("text"), outputs=list(data.get("outputs") or []))
            elif event == "run.completed":
                outcome.update(ok=bool(data.get("ok")), cancelled=bool(data.get("cancelled")))
            elif event == "error":
                outcome.update(ok=False, code=data.get("code"), message=data.get("message"))
            q.put(sse(event, {"run_id": run.run_id, "flow_id": fid, "seq": seq[0], **data}))

        def worker() -> None:
            try:
                self._work(run, flow, values, dry_run, emit)
            except Exception as e:
                log.exception("flow %s failed", fid)
                emit("error", {"code": "FLOW_FAILED", "message": f"{e.__class__.__name__}: {e}", "recoverable": True})
            finally:
                with self._lock:
                    self.runs.pop(run.run_id, None)
                visual.release(f"flow:{run.run_id}")  # the "controlling the mouse" badge goes away
                if self.on_finished and not dry_run and not highlight_only:
                    try:
                        self.on_finished(flow, outcome)
                    except Exception:
                        log.exception("flow listener failed")
                q.put(None)

        threading.Thread(target=worker, name=f"flow-{run.run_id}", daemon=True).start()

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

        return run.run_id, gen()

    @staticmethod
    def _inputs(flow: dict, given: dict) -> dict:
        out = {}
        for i in flow.get("inputs") or []:
            v = given.get(i["name"])
            if v in (None, ""):
                v = i.get("default")
            if v in (None, ""):
                raise ValidationFailed(f"Fill in '{i.get('label') or i['name']}'")
            if i.get("type") == "number":
                try:
                    v = float(v) if "." in str(v) else int(v)
                except ValueError:
                    raise ValidationFailed(f"'{i['name']}' must be a number")
            out[i["name"]] = v
        return out

    def _ctx(self, run: FlowRun, call_id: str, emit) -> ToolContext:
        def progress(message: str, pct: float | None) -> None:
            emit("tool.progress", {"call_id": call_id, "message": message, "pct": pct})

        return ToolContext(sandbox=self.sandbox, backup=self.backup, settings=self.settings, run_id=run.run_id,
                           call_id=call_id, cancel=run.cancel, progress_cb=progress,
                           extras={"llm": lambda: self._llm(run), **({"visual": dict(run.visual)} if run.visual else {})})

    def _llm(self, run: FlowRun):
        run.llm_calls += 1
        if self.llm_factory:
            return self.llm_factory()
        from llm import router
        from security import pii_guard as pii

        model = router.get_chat_model(self.settings, self.agent.llama, streaming=False)
        if pii.active(self.settings):  # cloud mode: mask before anything leaves the PC (SPEC §22.1)
            cfg = pii.settings_of(self.settings)
            model = pii.GuardedModel(model, pii.Guard(pii.Vault(), cfg["contacts"], cfg["allowed_email_domains"]))
        return model

    def _title(self, step: dict, args: dict) -> str:
        if step.get("title"):
            return step["title"]
        if step["tool"] == HUMAN_REVIEW:
            return "Pause for human review"
        if step["tool"] == LLM_PROMPT:
            p = str(args.get("prompt") or "")
            return "Ask the AI: " + (p[:60] + "…" if len(p) > 60 else p)
        return summarize_call(step["tool"], args)

    def _classify(self, ctx: ToolContext, step: dict, args: dict) -> tuple[int, str, str | None]:
        if step["tool"] in (HUMAN_REVIEW, LLM_PROMPT):
            return 1, "read", None
        c = classify_call(ctx, step["id"], step["tool"], args)
        return c.tier, c.risk, c.error

    @staticmethod
    def _is_visual(step: dict) -> bool:
        spec = REGISTRY.get(step["tool"])
        return spec is not None and spec.group in visual.GROUPS

    def _highlight_skip(self, run: FlowRun, step: dict, tier: int) -> bool:
        """Highlight-only dry run: visual steps only outline their target; any other step that changes something
        (or asks the model) is skipped."""
        if not (run.visual and run.visual.get("highlight_only")) or self._is_visual(step):
            return False
        return step["tool"] in (HUMAN_REVIEW, LLM_PROMPT) or tier >= 2

    def _needs_approval(self, step: dict, tier: int, run: FlowRun | None = None) -> bool:
        if run is not None and run.visual and run.visual.get("highlight_only"):
            return False  # nothing is clicked, typed or changed: no approval card
        if step.get("require_approval") or step["tool"] == HUMAN_REVIEW:
            return True
        if tier >= 3:
            return True
        return tier == 2 and bool(self.settings.get("hitl.tier2_requires_approval"))

    def _work(self, run: FlowRun, flow: dict, inputs: dict, dry_run: bool, emit) -> None:
        steps = [s for s in flow.get("steps") or [] if s.get("enabled", True)]
        highlight = bool(run.visual and run.visual.get("highlight_only"))
        emit("run.started", {"flow": flow.get("name"), "dry_run": dry_run, "mode": "flow",
                             "visual": bool(run.visual), "highlight_only": highlight})
        results: dict[str, dict] = {}
        plan = []
        ctx0 = self._ctx(run, "plan", emit)
        for s in steps:
            try:
                args = render(s.get("args") or {}, inputs, results, dry=True)
            except FlowError as e:
                args, err = s.get("args") or {}, str(e)
            else:
                err = None
            tier, risk, cerr = self._classify(ctx0, s, args) if err is None else (1, "read", err)
            plan.append({"id": s["id"], "title": self._title(s, args), "tool": s["tool"], "tier": tier, "risk": risk,
                         "args": args, "pause": self._needs_approval(s, tier, run), "error": cerr or err,
                         "status": "pending"})
        emit("plan", {"steps": plan})
        if dry_run:
            problems = [p for p in plan if p["error"]]
            for p in plan:
                emit("step.updated", {"step_id": p["id"], "status": "failed" if p["error"] else "skipped"})
            text = (f"Dry run: {len(plan)} step(s) checked, nothing was changed. "
                    + (f"{len(problems)} step(s) have problems." if problems else "Everything looks runnable."))
            emit("message.final", {"text": text, "outputs": [], "dry_run": True})
            emit("run.completed", {"ok": not problems, "dry_run": True, "llm_calls": 0})
            return
        outputs: list[str] = []
        failed = 0
        stopped = False
        vkey = f"flow:{run.run_id}"
        skipped = 0
        for s in steps:
            if run.cancel.is_set() or (run.visual and visual.is_aborted(vkey)):
                stopped = True
                break
            sid = s["id"]
            call_id = f"{run.run_id}:{sid}"
            ctx = self._ctx(run, call_id, emit)
            try:
                args = render(s.get("args") or {}, inputs, results)
            except FlowError as e:
                res = ToolResult(False, str(e))
                tier, approval = 1, "auto"
                args = s.get("args") or {}
            else:
                tier, risk, cerr = self._classify(ctx, s, args)
                approval = "auto"
                res = None
                if cerr:
                    res = ToolResult(False, cerr)
                elif self._highlight_skip(run, s, tier):
                    emit("step.updated", {"step_id": sid, "status": "skipped"})
                    results[sid] = {"ok": True, "summary": "Skipped in the highlight-only dry run", "output": None,
                                    "outputs": [], "data": None, "text": None}
                    skipped += 1
                    continue
                elif self._needs_approval(s, tier, run):
                    emit("step.updated", {"step_id": sid, "status": "awaiting"})
                    if run.visual:
                        visual.release(vkey)  # waiting for the user: Star Desk is not moving the mouse
                    decision, new_args = self._wait(run, s, args, tier, risk, call_id, ctx, emit)
                    if decision == "stop":
                        self._audit(run, s["tool"], tier, args, "rejected", False, "Stopped by you", None)
                        emit("tool.result", {"call_id": call_id, "tool": s["tool"], "ok": False,
                                             "summary": "Stopped by you", "preview": None, "op_id": None,
                                             "outputs": []})
                        emit("step.updated", {"step_id": sid, "status": "skipped"})
                        stopped = True
                        break
                    approval = "approved"
                    if decision == "edit" and new_args is not None:
                        args, approval = new_args, "edited"
                        tier, risk, cerr = self._classify(ctx, s, args)
                        if cerr:
                            res = ToolResult(False, cerr)
            if s["tool"] == HUMAN_REVIEW and res is None:
                res = ToolResult(True, "Reviewed — continuing")
                results[sid] = {"ok": True, "summary": res.summary, "output": None, "outputs": [], "data": None}
                emit("step.updated", {"step_id": sid, "status": "done"})
                continue
            emit("tool.call", {"call_id": call_id, "tool": s["tool"], "tier": tier, "args": args,
                               "summary": self._title(s, args), "step_id": sid})
            emit("step.updated", {"step_id": sid, "status": "running"})
            t0 = time.time()
            if res is None:
                res = self._llm_step(run, args, emit) if s["tool"] == LLM_PROMPT else execute_call(ctx, s["tool"], args)
            ms = int((time.time() - t0) * 1000)
            self._audit(run, s["tool"], tier, args, approval, res.ok, res.summary, ms)
            emit("tool.result", {"call_id": call_id, "tool": s["tool"], **res.to_event()})
            emit("step.updated", {"step_id": sid, "status": "done" if res.ok else "failed"})
            for o in res.outputs:
                if o not in outputs:
                    outputs.append(o)
            data = res.data if isinstance(res.data, (dict, list, str, int, float, bool)) or res.data is None \
                else str(res.data)
            results[sid] = {"ok": res.ok, "summary": res.summary, "output": res.outputs[0] if res.outputs else None,
                            "outputs": list(res.outputs), "data": data,
                            "text": data.get("text") if isinstance(data, dict) else None}
            if not res.ok:
                failed += 1
                if not s.get("continue_on_error"):
                    emit("message.final", {"text": f"The flow stopped at step '{self._title(s, args)}': {res.summary}",
                                           "outputs": outputs})
                    emit("run.completed", {"ok": False, "failed_step": sid, "llm_calls": run.llm_calls})
                    return
        if stopped:
            why = " Visual control was stopped (Esc pressed twice)." if run.visual and visual.is_aborted(vkey) else ""
            emit("message.final", {"text": "Flow stopped." + why, "outputs": outputs, "cancelled": True})
            emit("run.completed", {"ok": False, "cancelled": True, "llm_calls": run.llm_calls})
            return
        done = len(results) - skipped
        text = f"Flow finished: {done} step(s) ran" + (f", {failed} failed (continued)." if failed else ".")
        if run.visual and run.visual.get("highlight_only"):
            text = (f"Highlight-only dry run: {done} step(s) shown on screen, nothing was clicked or typed"
                    + (f"; {skipped} other step(s) skipped." if skipped else "."))
        emit("message.final", {"text": text, "outputs": outputs})
        emit("run.completed", {"ok": failed == 0, "llm_calls": run.llm_calls})

    def _wait(self, run: FlowRun, step: dict, args: dict, tier: int, risk: str, call_id: str, ctx, emit):
        approval_id = "fap_" + uuid.uuid4().hex[:10]
        if step["tool"] in (HUMAN_REVIEW, LLM_PROMPT):
            action = {"call_id": call_id, "tool": step["tool"], "tier": tier, "risk": risk,
                      "title": self._title(step, args), "details": args, "preview": None,
                      "editable_fields": ["prompt"] if step["tool"] == LLM_PROMPT else []}
        else:
            from tools.base import Classified

            action = describe_call(ctx, Classified(call_id, step["tool"], args, tier, risk))
        payload = {"approval_id": approval_id, "run_id": run.run_id, "flow": True, "step_id": step["id"],
                   "tier": tier, "review": step["tool"] == HUMAN_REVIEW, "args": args,
                   "message": str(args.get("message") or "") if step["tool"] == HUMAN_REVIEW else "",
                   "actions": [action]}
        run.waiting = approval_id
        emit("approval.required", payload)
        try:
            decision, new_args = run.decisions.get(timeout=APPROVAL_TIMEOUT_S)
        except queue.Empty:
            decision, new_args = "stop", None
        run.waiting = None
        emit("approval.resolved", {"approval_id": approval_id, "decision": decision})
        return decision, new_args

    def _llm_step(self, run: FlowRun, args: dict, emit) -> ToolResult:
        from langchain_core.messages import HumanMessage

        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return ToolResult(False, "This AI step has no prompt")
        self.agent.wake_model(emit) if not self.llm_factory else None
        with self.agent.llama.use():
            model = self._llm(run)
            out = model.invoke([HumanMessage(content=prompt)])
        text = strip_think(out.content if isinstance(out.content, str) else str(out.content)).strip()
        short = text if len(text) <= 160 else text[:157] + "…"
        return ToolResult(True, short or "(empty answer)", data={"text": text},
                          preview=text_preview(text))

    def _audit(self, run: FlowRun, tool: str, tier: int, args: dict, approval: str, ok: bool, summary: str,
               ms: int | None) -> None:
        mcp = tool.startswith("mcp_") or (tool in REGISTRY and REGISTRY[tool].group.startswith("mcp:"))
        self.agent.audit.record(tool=tool, run_id=run.run_id, thread_id=None, source="mcp" if mcp else "flow",
                                llm_mode=None, model=None, tier=tier, paths=target_paths(args),
                                approval_status=approval, ok=ok, error_code=None if ok else error_code_for(summary),
                                duration_ms=ms, summary=summary)
