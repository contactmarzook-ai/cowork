"""FastAPI application: wiring, auth, error handling, routes (SPEC §4)."""
from __future__ import annotations

import logging
import os
import platform
import asyncio
import base64
import json
import secrets as pysecrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import psutil
from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from agent.service import AgentService, sse
from core.db import Database
from core.errors import Conflict, CoworkError, NotFound, ValidationFailed
from core.memory import MemoryStore
from core import brand as brand_mod
from core import visual
from core.flows import is_visual_tool, match_flow
from core.notify import NotificationHub
from core.scheduler import PRESETS, Scheduler, run_skill_schedule
from core.skills import SkillStore, draft_from_thread, render as render_skill, render_steps
from core.paths import IS_WINDOWS, data_dir, logs_dir
from core.settings import PROVIDERS, Settings
from llm import router as llm_router
from llm.llama_manager import LlamaManager
from llm.models import ModelManager
from security.backup import BackupService, default_workspace_key
from security.sandbox import Sandbox, _norm
from tools import mcp_client
from tools import office_live
from tools import outlook as outlook_mod
from tools.base import REGISTRY, load_all_tools
from tools.files import entry, is_hidden, onedrive_locations
from tools.preview import build_preview

log = logging.getLogger(__name__)
VERSION = "2.10.1"
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class Container:
    """Everything a request may need. One per process."""

    def __init__(self, data: Path | None = None, start_llama: bool = True):
        d = data or data_dir()
        d.mkdir(parents=True, exist_ok=True)
        self.data_path = d
        self.settings = Settings(d / "config.json")
        self.db = Database(d / "cowork.db")
        self.clipboard_dir = d / "clipboard_uploads"
        self.clipboard_dir.mkdir(parents=True, exist_ok=True)
        self.transcripts_dir = d / "transcripts"  # audio_transcribe cache (SPEC §22.2)
        self.transcripts_dir.mkdir(parents=True, exist_ok=True)
        from tools import audio as audio_mod

        audio_mod.TRANSCRIPTS_DIR = self.transcripts_dir
        self.recordings_dir = d / "recordings"  # live meeting recorder (SPEC §26.1)
        self.recordings_dir.mkdir(parents=True, exist_ok=True)
        self.sandbox = Sandbox(self.settings.workspace_roots,
                               read_only_roots=[str(self.clipboard_dir), str(self.transcripts_dir),
                                                str(self.recordings_dir)])
        from core.meeting_recorder import MeetingRecorder

        self.meetings = MeetingRecorder(self.recordings_dir, self.settings)
        self.backup = BackupService(self.db, self.sandbox, history_root=d / "history",
                                    workspace_key=self._workspace_key)
        self.llama = LlamaManager(self.settings)
        self.models = ModelManager(self.settings, self.llama)
        # v2.3 connected features (SPEC §34): tools read the live settings / llama slots through these modules
        from core import online as online_mod
        from tools import helpers as helpers_mod

        online_mod.set_settings(self.settings)
        helpers_mod.set_llama(self.llama)
        load_all_tools()
        outlook_mod.BRIDGE.enabled = bool(self.settings.get("outlook.enabled", True)) and \
            self.settings.get("outlook_choice") != "skipped"
        self.backup.register_undo_handler("outlook_draft_created", outlook_mod.undo_draft)
        self.backup.register_undo_handler("outlook_moved", outlook_mod.undo_move)
        self.backup.register_undo_handler("office_live_snapshot", office_live.undo_snapshot)
        _install_demo_office()
        self.mcp = mcp_client.McpManager(d / "mcp_servers.json", logs_dir())
        self.mcp.memory_mb = int(self.settings.get("isolation.mcp_memory_mb", 2048) or 2048)
        mcp_client.set_manager(self.mcp)
        self.agent = AgentService(self.settings, self.sandbox, self.backup, self.llama, self.db,
                                  d / "checkpoints.db")
        self.skills = SkillStore(d / "skills")
        self.memory = MemoryStore(d / "memory")
        # v2.2 projects (SPEC §33.1)
        from core import projects as projects_mod

        self.projects = projects_mod.ProjectStore(self.db, self.sandbox)
        projects_mod.STORE = self.projects
        self.agent.projects = self.projects
        self.agent.memory = self.memory
        self.notify = NotificationHub()
        # v2.5 team reporting (SPEC §36): every job run is reported (when switched on); chats never are
        from core.team_report import TeamReporter

        self.team = TeamReporter(self.db, self.settings, self.agent.audit)
        self.agent.run_listeners.append(self.team.run_finished)
        # v2.7 chat from Teams (SPEC §38.4): idle until switched on, signed in and a chat is chosen
        from core.teams_chat import TeamsChat

        self.teams_chat = TeamsChat(self.db, self.settings, self.agent, self.agent.audit, start=True)
        self.scheduler = Scheduler(self.db, self.settings,
                                   lambda sch: self._job("schedule", sch["name"], self._schedule_trigger(sch),
                                                         lambda: run_skill_schedule(self.agent, self.skills,
                                                                                    self.settings, sch)),
                                   notify=self.notify, validate=self._validate_schedule)
        from core.hot_folders import HotFolders, run_hot_folder
        from core.packs import PackService

        self.packs = PackService(self.skills, self.memory, self.settings, d / "packs", VERSION)

        self.hot = HotFolders(self.db, self.settings,
                              lambda rule, path: self._job(
                                  "hot_folder", rule["name"], f"New file {self.team.file_label(path)} in the hot folder",
                                  lambda: run_hot_folder(self.agent, self.skills, self.settings, rule, path)),
                              notify=self.notify, validate=self._validate_hot_folder)
        from core.email_triggers import EmailTriggers, OutlookMailSource, run_email_trigger

        self.mail_source = DEMO_MAIL or OutlookMailSource()
        self.email = EmailTriggers(
            self.db, self.settings, lambda: self.mail_source,
            lambda rule, mail, files: self._job(
                "email_trigger", rule["name"],
                f"An email matched the rule ({len(files or [])} attachment{'s' if len(files or []) != 1 else ''})",
                lambda: run_email_trigger(self.agent, self.skills, self.settings, rule, mail, files)),
            notify=self.notify, validate=self._validate_email_trigger)  # SPEC §30
        from core import rag

        self.rag = rag.RagIndex(self.db, self.settings)
        rag.set_index(self.rag)
        from core.doctor import Doctor

        self.doctor = Doctor(self)  # SPEC §24.3
        from agent.flow_runner import FlowRunner
        from core.flows import FlowStore
        from core.lowram import Watcher
        from tools.base import REGISTRY

        self.flows = FlowStore(d / "flows", known_tools=lambda: [n for n, s in REGISTRY.items() if s.available()])
        self.flow_runner = FlowRunner(self.agent, self.flows)  # SPEC §27.1
        self.flow_runner.on_finished = self._flow_finished
        visual.register_hook("thread", self.agent.cancel)  # double-Esc cancels the chat run behind the clicks
        visual.register_hook("flow", self.flow_runner.cancel)
        self.lowram = Watcher(self.llama)  # SPEC §27.3
        self._audit_pruned_at = 0.0
        self.start_llama = start_llama
        self.server = None  # uvicorn.Server, set by main.py

    # ---- team reporting (SPEC §36) -------------------------------------
    def _job(self, source: str, task: str, trigger: str, fn):
        """Run one job and queue its result for the Teams channel (never fails or slows the job)."""
        from datetime import datetime, timezone

        started, t0 = datetime.now(timezone.utc), time.monotonic()
        try:
            tid, status, message = fn()
        except Exception as e:
            self.team.report(source, task, "failed", trigger=trigger, message=str(getattr(e, "message", e)),
                             started=started, duration_ms=int((time.monotonic() - t0) * 1000),
                             error_code=getattr(e, "code", None))
            raise
        self.team.report(source, task, status, trigger=trigger, message=message, thread_id=tid, started=started,
                         duration_ms=int((time.monotonic() - t0) * 1000))
        return tid, status, message

    @staticmethod
    def _schedule_trigger(sch: dict) -> str:
        when = sch.get("cron_or_preset") or sch.get("when") or ""
        return f"Schedule ({when})" if when else "Schedule"

    def _flow_finished(self, flow: dict, outcome: dict) -> None:
        from datetime import datetime, timezone

        status = "stopped" if outcome.get("cancelled") else "success" if outcome.get("ok") else "failed"
        started = datetime.fromtimestamp(outcome.get("started") or time.time(), timezone.utc)
        self.team.report("flow", flow.get("name") or flow.get("id") or "Flow", status, trigger="▶ Run flow",
                         message=outcome.get("message") or outcome.get("text") if status == "failed" else None,
                         started=started, outputs=outcome.get("outputs") or [],
                         error_code=outcome.get("code") or ("FLOW_STEP_FAILED" if status == "failed" else None))

    def _workspace_key(self, ws: Path) -> str:
        n = _norm(ws)
        for w in self.settings.workspaces():
            try:
                if _norm(Path(w["path"]).resolve()) == n:
                    return w["id"]
            except OSError:
                continue
        return default_workspace_key(ws)

    def _validate_schedule(self, rec: dict) -> None:
        sk = self.skills.skill(rec["skill_id"]) if rec.get("skill_id") else None
        if sk is None:
            raise ValidationFailed("Pick a skill for the schedule")
        if rec.get("workspace_id") and not any(w["id"] == rec["workspace_id"] for w in self.settings.workspaces()):
            raise ValidationFailed("Unknown workspace")
        render_skill(sk, rec.get("inputs") or {})  # every input filled (or has a default)

    def _validate_hot_folder(self, rec: dict) -> None:
        sk = self.skills.skill(rec["skill_id"]) if rec.get("skill_id") else None
        if sk is None:
            raise ValidationFailed("Pick a skill for the hot folder")
        inputs = dict(rec.get("inputs") or {})
        if sk.inputs:
            inputs[sk.inputs[0]["name"]] = str(Path(rec["folder_path"]) / "example.pdf")
        render_skill(sk, inputs)  # the new file fills the first input; the rest must be filled or defaulted

    def _validate_email_trigger(self, rec: dict) -> None:
        sk = self.skills.skill(rec["skill_id"]) if rec.get("skill_id") else None
        if sk is None:
            raise ValidationFailed("Pick a skill for the email trigger")
        inputs = dict(rec.get("inputs") or {})
        if sk.inputs:
            inputs[sk.inputs[0]["name"]] = str(Path(rec["save_folder"]) / "example.xlsx")
        render_skill(sk, inputs)  # the attachment (or subject) fills the first input; the rest must be filled

    def clean_clipboard(self, days: int = 7) -> int:
        cutoff = time.time() - days * 86400
        n = 0
        for p in self.clipboard_dir.glob("*"):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink()
                    n += 1
            except OSError:
                pass
        return n

    def startup(self) -> None:
        try:
            self.clean_clipboard()
        except Exception:
            log.exception("clipboard cleanup failed")
        try:
            added = self.skills.install_builtins()
            if added:
                log.info("installed built-in skills: %s", ", ".join(added))
        except Exception:
            log.exception("built-in skills could not be installed")
        self.prune_audit()
        try:
            self.backup.prune()
            office_live.prune_snapshots()
        except Exception:
            log.exception("history prune failed")
        try:
            self.mcp.start()
        except Exception:
            log.exception("MCP servers failed to start")
        if self.start_llama:
            self.llama.start_async()
            self.rag.refresh_enabled()  # opted-in folders: one incremental pass, later, in the background
            self.lowram.start()
        else:
            self.llama.state = "mock"

    def prune_audit(self) -> None:
        """Retention (SPEC §24.1): at startup, then at most hourly when the log is read."""
        if time.time() - self._audit_pruned_at < 3600:
            return
        self._audit_pruned_at = time.time()
        try:
            n = self.agent.audit.prune()
            self.agent.metrics.prune(self.agent.audit.retention_days())
            if n:
                log.info("audit log: pruned %s row(s)", n)
        except Exception:
            log.exception("audit prune failed")

    def shutdown(self) -> None:
        self.meetings.shutdown()  # flush a recording still running when the app quits
        self.lowram.stop()
        for rid in list(self.flow_runner.runs):
            self.flow_runner.cancel(rid)
        visual.abort_all("Star Desk is closing")
        try:
            from tools import visual_web

            visual_web.shutdown()
        except Exception:
            pass
        self.rag.stop()
        self.team.stop()
        self.teams_chat.stop()
        self.llama.stop()
        self.mcp.shutdown()


DEMO_MAIL = None  # DemoMailSource when COWORK_DEMO_OFFICE=1 in dev mode


def _install_demo_office() -> None:
    """Dev/demo only: simulated Office apps so Live Office and email flows can be shown without Office."""
    if os.environ.get("COWORK_DEMO_OFFICE") != "1" and os.environ.get("COWORK_DEMO_OUTLOOK") != "1":
        return
    if os.environ.get("COWORK_DEV") != "1":
        log.warning("COWORK_DEMO_* flags are ignored outside dev mode")
        return
    from devtools import fake_office

    folder = data_dir() / "demo_office"  # simulated files live here (Save / Undo restore copies land here)
    folder.mkdir(parents=True, exist_ok=True)
    apps = fake_office.demo_desktop(folder)
    if os.environ.get("COWORK_DEMO_OFFICE") == "1":
        office_live.set_bridge(office_live.OfficeBridge(get_active=fake_office.make_get_active(apps),
                                                        foreground=lambda: "excel"))
    if os.environ.get("COWORK_DEMO_OFFICE") == "1":  # simulated incoming mail for email triggers (SPEC §30.5)
        global DEMO_MAIL
        from core.email_triggers import DemoMailSource

        DEMO_MAIL = DemoMailSource()
    if os.environ.get("COWORK_DEMO_OUTLOOK") == "1":
        ol = fake_office.FakeOutlook()
        outlook_mod.BRIDGE = outlook_mod.OutlookBridge(dispatcher=lambda: ol)
    log.info("demo Office simulation enabled")


# ---------------------------------------------------------------------------
# request bodies
# ---------------------------------------------------------------------------
class WorkspaceIn(BaseModel):
    path: str
    label: Optional[str] = None


class OnboardingIn(BaseModel):
    workspaces: list[str] = []
    outlook: str = "skipped"


class ApiKeyIn(BaseModel):
    api_key: str


class ImportIn(BaseModel):
    path: str
    mode: str = "copy"


class DownloadIn(BaseModel):
    catalog_id: str


class ActivateIn(BaseModel):
    file: str


class ThreadIn(BaseModel):
    title: Optional[str] = None
    project_id: Optional[str] = None


class ProjectIn(BaseModel):
    name: str
    instructions: str = ""
    memory: str = ""
    files: list[str] = []


class ProjectPatch(BaseModel):
    name: Optional[str] = None
    instructions: Optional[str] = None
    memory: Optional[str] = None
    files: Optional[list[str]] = None


class SuggestionDecisionIn(BaseModel):
    decision: str  # accept | dismiss
    text: Optional[str] = None


class SampleWorkspaceIn(BaseModel):
    path: Optional[str] = None


class ChatIn(BaseModel):
    thread_id: Optional[str] = None
    message: str
    context_files: list[str] = []
    live_office_context: Optional[dict[str, Any]] = None
    pii_decision: Optional[str] = None  # answer to a pii.review event: mask | send (SPEC §22.1)
    source: Optional[str] = None  # chat | quick_prompt (audit log, SPEC §24.1)
    web: Optional[bool] = None  # 🌐 Web toggle in the chat box: False = no web tools this turn (SPEC §39.1)
    answer_style: Optional[str] = None  # short | normal | deep (SPEC §39.2)
    visual: Optional[bool] = None  # Visual toggle: True offers the visual browser / app tools (SPEC §42)


class ApproveIn(BaseModel):
    thread_id: str
    approval_id: str
    decision: str
    edited_args: Optional[dict[str, Any]] = None
    comment: Optional[str] = None
    # copy-first safety (SPEC §41.3): call_id -> "copy" (default) | "original"
    file_choices: Optional[dict[str, str]] = None


class PlanDecisionIn(BaseModel):
    thread_id: str
    review_id: str
    decision: str  # run | cancel
    steps: Optional[list[dict[str, Any]]] = None  # edited plan: [{id?, title}] in order; dropped steps left out


class CancelIn(BaseModel):
    thread_id: str


class SkillIn(BaseModel):
    text: str
    id: Optional[str] = None


class SkillTextIn(BaseModel):
    text: str


class SkillRunIn(BaseModel):
    inputs: dict[str, Any] = {}
    thread_id: Optional[str] = None
    context_files: list[str] = []
    live_office_context: Optional[dict[str, Any]] = None
    pii_decision: Optional[str] = None


class FlowRunIn(BaseModel):
    inputs: dict = Field(default_factory=dict)
    dry_run: bool = False
    highlight_only: bool = False  # visual flows: outline each target on screen, click / type nothing (SPEC §42.4)


class FlowMatchIn(BaseModel):
    text: str = Field(..., max_length=500)


class FlowDecisionIn(BaseModel):
    approval_id: str
    decision: str
    args: dict | None = None


class FlowFromThreadIn(BaseModel):
    name: str | None = None
    mode: str | None = None  # background | visual; default: visual when any step is a visual one


class MeetingStartIn(BaseModel):
    title: Optional[str] = None


class MemoryIn(BaseModel):
    text: str


class ThreadPatch(BaseModel):
    pinned: Optional[bool] = None
    title: Optional[str] = None
    project_id: Optional[str] = None  # "" takes the chat out of its project


class ScheduleIn(BaseModel):
    name: str
    skill_id: str
    workspace_id: Optional[str] = None
    inputs: dict[str, Any] = {}
    cron_or_preset: str
    enabled: bool = True


class SchedulePatch(BaseModel):
    name: Optional[str] = None
    skill_id: Optional[str] = None
    workspace_id: Optional[str] = None
    inputs: Optional[dict[str, Any]] = None
    cron_or_preset: Optional[str] = None
    enabled: Optional[bool] = None


class RefreshIn(BaseModel):
    path: str


class PackExportIn(BaseModel):
    name: str
    description: str = ""
    role: str = ""
    version: str = "1.0.0"
    skill_ids: list[str] = []
    include_brand_templates: bool = False
    memory_workspace_id: Optional[str] = None
    output_dir: Optional[str] = None


class PackImportIn(BaseModel):
    path: str
    confirm: bool = False
    overwrite: bool = False
    apply_templates: bool = False
    memory_workspace_id: Optional[str] = None


class HotFolderIn(BaseModel):
    name: str
    folder_path: str
    glob_pattern: str = "*"
    skill_id: str
    inputs: dict[str, Any] = {}
    enabled: bool = True
    debounce_seconds: float = 3


class HotFolderPatch(BaseModel):
    name: Optional[str] = None
    folder_path: Optional[str] = None
    glob_pattern: Optional[str] = None
    skill_id: Optional[str] = None
    inputs: Optional[dict[str, Any]] = None
    enabled: Optional[bool] = None
    debounce_seconds: Optional[float] = None


class EmailTriggerIn(BaseModel):
    name: str
    mail_folder: str = "Inbox"
    sender: str = ""
    subject_contains: str = ""
    body_contains: str = ""
    attachment_pattern: str = ""
    save_folder: str
    skill_id: str
    inputs: dict[str, Any] = {}
    max_runs_per_hour: int = 10
    process_backlog: bool = False
    enabled: bool = True


class EmailTriggerPatch(BaseModel):
    name: Optional[str] = None
    mail_folder: Optional[str] = None
    sender: Optional[str] = None
    subject_contains: Optional[str] = None
    body_contains: Optional[str] = None
    attachment_pattern: Optional[str] = None
    save_folder: Optional[str] = None
    skill_id: Optional[str] = None
    inputs: Optional[dict[str, Any]] = None
    max_runs_per_hour: Optional[int] = None
    process_backlog: Optional[bool] = None
    enabled: Optional[bool] = None


class SimulateEmailIn(BaseModel):
    sender: str
    subject: str
    body: str = ""
    attachments: list[str] = []
    folder: str = "Inbox"


class HotFolderTestIn(BaseModel):
    path: str


class SchedulerStateIn(BaseModel):
    paused: bool


class ClipboardIn(BaseModel):
    data_base64: str
    mime: str = "image/png"


class McpConfigIn(BaseModel):
    text: str


class McpServerPatch(BaseModel):
    enabled: bool


class McpTokenIn(BaseModel):
    token: str = Field(..., min_length=1, max_length=8000)


class WebhookIn(BaseModel):
    url: str


class UpdateImportIn(BaseModel):
    path: str


class QualityRunIn(BaseModel):
    tasks: Optional[list[str]] = None
    categories: Optional[list[str]] = None


class SearchKeyIn(BaseModel):
    provider: str
    key: str = Field(..., min_length=8, max_length=300)


class WebTestIn(BaseModel):
    url: str = Field(..., min_length=1, max_length=2000)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _forbidden_workspace(p: Path) -> str | None:
    s = _norm(p)
    if p.parent == p:
        return "A whole drive cannot be a workspace. Pick a folder."
    forbidden = [data_dir()]
    if IS_WINDOWS:
        for var in ("WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            v = os.environ.get(var)
            if v:
                forbidden.append(Path(v))
    else:
        forbidden += [Path(x) for x in ("/bin", "/boot", "/dev", "/etc", "/lib", "/proc", "/sbin", "/sys", "/usr")]
    for f in forbidden:
        fn = _norm(f.resolve())
        if s == fn or s.startswith(fn + os.sep):
            return f"{f} is a system or app folder and cannot be a workspace."
    if s == _norm(Path.home().resolve()):
        return "Your whole user folder is too broad. Pick Documents, Desktop, or a specific folder."
    return None


def _workspace_kind(p: Path) -> str:
    n = _norm(p)
    for od in onedrive_locations():
        on = _norm(od["path"])
        if n == on or n.startswith(on + os.sep):
            return "onedrive"
    return "local"


def _suggested_folders() -> list[str]:
    home = Path.home()
    cands = [home / "Documents", home / "Desktop", home / "Downloads"]
    for od in onedrive_locations():
        cands += [Path(od["path"]) / "Documents", Path(od["path"]) / "Desktop", Path(od["path"])]
    seen, out = set(), []
    for c in cands:
        if c.is_dir() and _norm(c) not in seen:
            seen.add(_norm(c))
            out.append(str(c))
    return out


def _outlook_status(c: Container, refresh: bool = False) -> dict:
    bridge = outlook_mod.BRIDGE
    if not bridge.enabled and not refresh:
        return {"available": False, "reason": "Outlook features are turned off", "enabled": False}
    st = dict(bridge.status(refresh=refresh))
    st["enabled"] = bridge.enabled
    return st


# ---------------------------------------------------------------------------
# app factory
# ---------------------------------------------------------------------------
def create_app(container: Container | None = None, token: str | None = None) -> FastAPI:
    c = container or Container()
    tok = token or os.environ.get("COWORK_TOKEN") or ("dev-token" if os.environ.get("COWORK_DEV") == "1"
                                                      else pysecrets.token_hex(16))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        c.startup()
        c.scheduler.start()
        c.hot.start()
        c.email.start()
        from core import startup as startup_markers

        startup_markers.step("services")  # splash: last step before /health answers (SPEC §28)
        yield
        c.email.stop()
        c.hot.stop()
        await c.scheduler.stop()
        c.shutdown()

    app = FastAPI(title="Star Desk backend", version=VERSION, lifespan=lifespan)
    app.state.c = c
    app.state.token = tok
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Thread-Id", "X-Bundle-Path"],
                       allow_credentials=False)

    @app.middleware("http")
    async def auth(request: Request, call_next):
        if request.method == "OPTIONS" or request.url.path in ("/health", "/docs", "/openapi.json"):
            return await call_next(request)
        given = request.headers.get("x-cowork-token") or request.query_params.get("token")
        if not given or not pysecrets.compare_digest(given, tok):
            return JSONResponse({"error": {"code": "UNAUTHORIZED", "message": "Missing or invalid token",
                                           "details": {}}}, status_code=401)
        return await call_next(request)

    @app.exception_handler(CoworkError)
    async def cowork_error(_req: Request, e: CoworkError):
        return JSONResponse(e.to_dict(), status_code=e.status)


    # ---------------- system ----------------
    @app.get("/health")
    def health():
        return {"status": "ok", "version": VERSION, "llm": llm_router.describe(c.settings, c.llama)}

    @app.get("/api/system/info")
    def system_info():
        return {"platform": "win32" if IS_WINDOWS else platform.system().lower(), "version": VERSION,
                "data_dir": str(data_dir()), "models_dir": str(c.settings.models_dir()),
                "onedrive": onedrive_locations(), "outlook": _outlook_status(c),
                "cpu_threads": psutil.cpu_count() or 1,
                "ram_gb": round(psutil.virtual_memory().total / 1024 ** 3, 1), "llama": c.llama.status()}

    @app.post("/api/system/shutdown", status_code=202)
    def shutdown():
        def later():
            time.sleep(0.2)
            c.llama.stop()
            if c.server is not None:
                c.server.should_exit = True
            else:
                os._exit(0)

        threading.Thread(target=later, daemon=True).start()
        return {"ok": True}

    # ---------------- audit log & diagnostics (SPEC §24) ----------------
    def _audit_filters(request: Request) -> dict:
        qp = request.query_params
        return {k: qp.get(k) for k in ("from", "to", "source", "tool", "tier", "ok", "q", "approval_status", "run_id")
                if qp.get(k) not in (None, "")}

    @app.get("/api/audit")
    def audit_list(request: Request, limit: int = 100, offset: int = 0):
        c.prune_audit()
        try:
            return {**c.agent.audit.query(limit=limit, offset=offset, **_audit_filters(request)),
                    "tools": c.agent.audit.tools(), "retention_days": c.agent.audit.retention_days()}
        except ValueError as e:
            raise ValidationFailed(f"Bad filter: {e}")

    @app.get("/api/audit/export")
    def audit_export(request: Request, format: str = "csv"):
        data, media, name = c.agent.audit.export(format, **_audit_filters(request))
        return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/diagnostics/doctor")
    def diag_doctor(deep: bool = False):
        rep_ = c.doctor.run()
        if deep:  # optional SHA-256 of the active model (slow; outside the 3 s budget)
            rep_["checks"] = [c.doctor.check_model_integrity(deep=True) if x["id"] == "model_integrity" else x
                              for x in rep_["checks"]]
        return rep_

    @app.post("/api/diagnostics/fix/{fix_id}")
    def diag_fix(fix_id: str):
        out = c.doctor.fix(fix_id)
        out["report"] = c.doctor.run()
        return out

    @app.get("/api/diagnostics/stats")
    def diag_stats():
        return c.agent.metrics.engine_stats(c.llama)

    @app.get("/api/diagnostics/runs")
    def diag_runs(limit: int = 20, thread_id: Optional[str] = None):
        return c.agent.metrics.recent(max(1, min(limit, 200)), thread_id)

    @app.get("/api/diagnostics/runs/{run_id}")
    def diag_run(run_id: str):
        return c.agent.metrics.detail(run_id, c.agent.audit)

    @app.post("/api/diagnostics/support-bundle")
    def diag_bundle():
        from core import support_bundle

        path = support_bundle.build(c, c.doctor.run(), system_info())
        return FileResponse(path, media_type="application/zip", filename=path.name,
                            headers={"X-Bundle-Path": str(path)})

    # ---------------- onboarding ----------------
    @app.get("/api/onboarding/status")
    def onboarding_status():
        models_ok = bool(c.models.installed()) or (
            c.settings.get("llm.mode") == "cloud" and bool(c.settings.api_key(c.settings.get("llm.cloud.provider"))))
        return {"completed": bool(c.settings.get("onboarding_completed")),
                "steps": {"workspaces": bool(c.settings.workspaces()), "outlook": c.settings.get("outlook_choice"),
                          "model": models_ok}}

    @app.get("/api/onboarding/detect")
    def onboarding_detect():
        return {"onedrive": onedrive_locations(), "outlook": _outlook_status(c, refresh=True),
                "models": c.models.installed(), "importable_models": c.models.importable(),
                "suggested_workspaces": _suggested_folders(), "llama": c.llama.status()}

    @app.post("/api/onboarding/complete")
    def onboarding_complete(body: OnboardingIn):
        for p in body.workspaces:
            add_workspace(WorkspaceIn(path=p))
        choice = "connected" if body.outlook == "connected" else "skipped"
        c.settings.update({"onboarding_completed": True, "outlook_choice": choice,
                           "outlook": {"enabled": choice == "connected"}})
        outlook_mod.BRIDGE.enabled = choice == "connected"
        return {"completed": True}

    @app.post("/api/onboarding/sample-workspace")
    def onboarding_sample(body: SampleWorkspaceIn | None = None):
        """First-run (SPEC §33.3): create the sample folder, approve it as a workspace, return the guided tasks."""
        from core import first_run

        target = Path(os.path.expandvars(body.path)).expanduser() if body and body.path else None
        info = first_run.create_sample(target)
        p = Path(info["path"]).resolve()
        if not any(_norm(Path(w["path"])) == _norm(p) for w in c.settings.workspaces()):
            add_workspace(WorkspaceIn(path=str(p), label="Sample"))
        c.settings.update({"first_run": {"sample_path": str(p)}})
        return {**info, "path": str(p)}

    @app.get("/api/first-run")
    def first_run_state():
        from core import first_run

        sample = c.settings.get("first_run.sample_path")
        has_chats = bool(c.db.one("SELECT 1 AS x FROM threads LIMIT 1"))
        approved = bool(sample) and any(_norm(Path(w["path"])) == _norm(Path(sample)) for w in c.settings.workspaces())
        return {"sample_path": sample if approved and Path(sample).is_dir() else None, "has_chats": has_chats,
                "first_tasks": first_run.FIRST_TASKS, "dismissed": bool(c.settings.get("first_run.dismissed"))}

    @app.post("/api/first-run/dismiss")
    def first_run_dismiss():
        c.settings.update({"first_run": {"dismissed": True}})
        return {"dismissed": True}

    # ---------------- v2.2 projects (SPEC §33.1) ----------------
    @app.get("/api/projects")
    def projects_list():
        return c.projects.list()

    @app.post("/api/projects")
    def projects_create(body: ProjectIn):
        return c.projects.create(body.name, body.instructions, body.memory, body.files)

    @app.get("/api/projects/{pid}")
    def projects_get(pid: str):
        return c.projects.get(pid)

    @app.patch("/api/projects/{pid}")
    def projects_patch(pid: str, body: ProjectPatch):
        return c.projects.update(pid, **body.model_dump(exclude_none=True))

    @app.delete("/api/projects/{pid}", status_code=204)
    def projects_delete(pid: str):
        c.projects.delete(pid)
        return Response(status_code=204)

    @app.get("/api/projects/{pid}/suggestions")
    def projects_suggestions(pid: str, status: Optional[str] = "pending"):
        c.projects.get(pid)
        return c.projects.suggestions(project_id=pid, status=status or None)

    @app.get("/api/chat/threads/{tid}/memory-suggestions")
    def thread_suggestions(tid: str):
        return c.projects.suggestions(thread_id=tid)

    @app.post("/api/memory-suggestions/{sid}")
    def decide_suggestion(sid: str, body: SuggestionDecisionIn):
        r = c.projects.decide(sid, body.decision, body.text)
        c.agent.audit.record(tool="project_memory", run_id=None, thread_id=r.get("thread_id"), source="chat",
                       llm_mode=None, model=None, tier=None, approval_status="approved" if body.decision == "accept"
                       else "rejected", ok=True, summary=("Saved to project memory: " if body.decision == "accept"
                                                          else "Dismissed memory suggestion: ") + r["text"][:120])
        return r

    # ---------------- v2.2 voice dictation (SPEC §33.2) ----------------
    @app.post("/api/dictation")
    async def dictation(request: Request):
        from starlette.concurrency import run_in_threadpool

        from core import dictation as dict_mod

        body = await request.body()
        lang = str(c.settings.get("dictation.language", "") or "") or None
        return await run_in_threadpool(dict_mod.transcribe_bytes, c.settings, body,
                                       request.headers.get("content-type"), lang)

    # ---------------- workspaces & files ----------------
    @app.get("/api/workspaces")
    def list_workspaces():
        return [{**w, "exists": Path(w["path"]).is_dir()} for w in c.settings.workspaces()]

    @app.post("/api/workspaces")
    def add_workspace(body: WorkspaceIn):
        p = Path(os.path.expandvars(body.path)).expanduser()
        if not p.is_dir():
            raise ValidationFailed(f"Folder not found: {body.path}")
        p = p.resolve()
        why = _forbidden_workspace(p)
        if why:
            raise ValidationFailed(why)
        ws = c.settings.add_workspace(str(p), body.label, _workspace_kind(p))
        return {**ws, "exists": True}

    @app.delete("/api/workspaces/{ws_id}", status_code=204)
    def remove_workspace(ws_id: str):
        if any(w["id"] == ws_id for w in c.settings.workspaces()):
            c.rag.disable(ws_id)  # drop its search index too
        if not c.settings.remove_workspace(ws_id):
            raise NotFound("Workspace not found")
        return Response(status_code=204)

    # ---------------- v1.6 semantic search index (SPEC §21.2) ----------------
    @app.get("/api/rag/status")
    def rag_status():
        return c.rag.status()

    @app.post("/api/rag/workspaces/{ws_id}/index")
    def rag_index(ws_id: str):
        if not any(w["id"] == ws_id for w in c.settings.workspaces()):
            raise NotFound("Workspace not found")
        c.rag.enable(ws_id)
        return c.rag.status()

    @app.delete("/api/rag/workspaces/{ws_id}")
    def rag_remove(ws_id: str):
        c.rag.disable(ws_id)
        return c.rag.status()

    @app.post("/api/rag/cancel")
    def rag_cancel():
        c.rag.cancel()
        return c.rag.status()

    # ---------------- v1.6 Brand Kit (SPEC §21.3) ----------------
    @app.get("/api/brand")
    def brand_get():
        return brand_mod.public(c.settings)

    @app.put("/api/brand")
    def brand_put(body: dict[str, Any]):
        clean = brand_mod.validate(body or {})
        if clean:
            c.settings.update({"brand": clean})
        return brand_mod.public(c.settings)

    @app.get("/api/workspaces/{ws_id}/tree")
    def workspace_tree(ws_id: str, path: str = "", depth: int = 1):
        ws = next((w for w in c.settings.workspaces() if w["id"] == ws_id), None)
        if not ws:
            raise NotFound("Workspace not found")
        root = Path(ws["path"]).resolve()
        target = c.sandbox.resolve(str(root / path) if path else str(root), must_exist=True)
        out = []
        try:
            items = sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError as e:
            raise ValidationFailed(f"Cannot open folder: {e}")
        for p in items[:2000]:
            if is_hidden(p):
                continue
            out.append(entry(p, root))
        return out

    @app.get("/api/files/preview")
    def file_preview(path: str, sheet: Optional[str] = None):
        p = c.sandbox.resolve(path, must_exist=True)
        return build_preview(p, sheet)

    # ---------------- settings ----------------
    @app.get("/api/settings")
    def get_settings():
        return c.settings.public()

    @app.patch("/api/settings")
    def patch_settings(patch: dict[str, Any]):
        before_local = c.settings.get("llm.local")
        before_mode = c.settings.get("llm.mode")
        before_helpers = c.settings.get("helpers")
        c.settings.update(patch)
        if "teams_chat" in patch or "connectors" in patch:
            c.teams_chat.wake()
        if "outlook" in patch and isinstance(patch["outlook"], dict) and "enabled" in patch["outlook"]:
            outlook_mod.BRIDGE.enabled = bool(patch["outlook"]["enabled"])
            if patch["outlook"]["enabled"]:
                c.settings.update({"outlook_choice": "connected"})
        if before_mode != c.settings.get("llm.mode"):
            c.mcp.refresh_online()  # remote MCP servers run only in online mode (SPEC §34.4)
        slot_keys = (lambda h: (bool((h or {}).get("enabled")), (h or {}).get("local_slots")))
        if slot_keys(before_helpers) != slot_keys(c.settings.get("helpers")) and \
                c.settings.get("llm.mode") == "local" and c.llama.state in ("ready", "starting"):
            c.llama.restart_async()  # new llama-server --parallel slot count (SPEC §34.6)
        after_local = c.settings.get("llm.local")
        # the idle-unload timer (SPEC §27.3) is read live: changing it alone must not restart the engine
        strip = (lambda d: {k: v for k, v in (d or {}).items() if k != "idle_unload_minutes"})
        before_local, after_local = strip(before_local), strip(after_local)
        if (before_local != after_local and c.settings.get("llm.mode") == "local") or \
                (before_mode != "local" and c.settings.get("llm.mode") == "local" and c.llama.state in ("stopped", "error")):
            c.llama.restart_async()
        return c.settings.public()

    @app.put("/api/settings/api-keys/{provider}")
    def set_key(provider: str, body: ApiKeyIn):
        c.settings.set_api_key(provider, body.api_key)
        return {"provider": provider, "has_key": True}

    @app.delete("/api/settings/api-keys/{provider}", status_code=204)
    def delete_key(provider: str):
        if provider not in PROVIDERS:
            raise ValidationFailed("Unknown provider")
        c.settings.delete_api_key(provider)
        return Response(status_code=204)

    @app.post("/api/settings/test-llm")
    def test_llm():
        return llm_router.test_connection(c.settings, c.llama)

    # ---------------- models ----------------
    @app.get("/api/models")
    def models_overview():
        ov = c.models.overview()
        ov["catalog"] = [{**e, "catalog_id": e["id"], "title": e["name"], "notes": e["description"],
                          "size_gb": round(e["size_bytes"] / 1024 ** 3, 1)} for e in ov["catalog"]]
        return ov

    @app.post("/api/models/import")
    def models_import(body: ImportIn):
        return c.models.import_file(body.path, body.mode)

    @app.post("/api/models/download")
    def models_download(body: DownloadIn):
        return {"download_id": c.models.start_download(body.catalog_id)}

    @app.get("/api/models/download/{did}/events")
    def download_events(did: str):
        c.models.download_status(did)  # 404 early

        def gen():
            last = None
            while True:
                st = c.models.download_status(did)
                key = (st["state"], st["bytes"])
                if key != last:
                    last = key
                    if st["state"] == "downloading":
                        yield sse("progress", {"bytes": st["bytes"], "total": st["total"], "speed_bps": st["speed_bps"]})
                    elif st["state"] == "verifying":
                        yield sse("verifying", {})
                    elif st["state"] == "done":
                        yield sse("done", {"model": st.get("model")})
                        return
                    elif st["state"] in ("error", "cancelled"):
                        yield sse("error", {"message": st.get("error") or "Download cancelled"})
                        return
                time.sleep(0.5)

        return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.delete("/api/models/download/{did}", status_code=204)
    def download_cancel(did: str):
        c.models.cancel_download(did)
        return Response(status_code=204)

    # speech-to-text models for audio_transcribe (SPEC §22.2); downloads share the events route above
    @app.get("/api/models/speech")
    def speech_models():
        return c.models.speech_overview()

    @app.post("/api/models/speech/download")
    def speech_download(body: DownloadIn):
        return {"download_id": c.models.start_speech_download(body.catalog_id)}

    @app.post("/api/models/speech/import")
    def speech_import(body: ImportIn):
        return c.models.import_speech(body.path)

    @app.post("/api/models/speech/{model_id}/activate")
    def speech_activate(model_id: str):
        return c.models.activate_speech(model_id)

    @app.delete("/api/models/speech/{model_id}", status_code=204)
    def speech_delete(model_id: str):
        c.models.delete_speech(model_id)
        return Response(status_code=204)

    @app.post("/api/models/activate")
    def models_activate(body: ActivateIn):
        if c.settings.get("llm.mode") != "local":
            c.settings.update({"llm": {"mode": "local"}})
        return c.models.activate(body.file)

    @app.delete("/api/models/{file}", status_code=204)
    def models_delete(file: str):
        c.models.delete(file)
        return Response(status_code=204)

    # ---------------- chat ----------------
    @app.post("/api/chat/threads")
    def new_thread(body: ThreadIn | None = None):
        return c.agent.create_thread(body.title if body else None, body.project_id if body else None)

    @app.get("/api/chat/threads")
    def threads(q: Optional[str] = None):
        return c.agent.list_threads(q)

    @app.patch("/api/chat/threads/{tid}")
    def patch_thread(tid: str, body: ThreadPatch):
        return c.agent.update_thread(tid, body.pinned, body.title, body.project_id)

    @app.get("/api/chat/threads/{tid}")
    def thread(tid: str):
        return c.agent.get_thread(tid)

    @app.delete("/api/chat/threads/{tid}", status_code=204)
    def delete_thread(tid: str):
        c.agent.delete_thread(tid)
        return Response(status_code=204)

    @app.post("/api/chat/stream")
    def chat_stream(body: ChatIn):
        tid = body.thread_id or c.agent.create_thread()["thread_id"]
        gen = c.agent.stream_chat(tid, body.message, body.context_files, body.live_office_context,
                                  pii_decision=body.pii_decision,
                                  source="quick_prompt" if body.source == "quick_prompt" else "chat",
                                  web=body.web, answer_style=body.answer_style, visual_mode=body.visual)
        return StreamingResponse(gen, media_type="text/event-stream", headers={**SSE_HEADERS, "X-Thread-Id": tid})

    # ---------------- refreshable outputs (SPEC §23.4) ----------------
    @app.get("/api/outputs/origin")
    def output_origin(path: str):
        return c.agent.output_origin(path)

    @app.post("/api/outputs/refresh")
    def output_refresh(body: RefreshIn):
        tid, gen = c.agent.stream_refresh(body.path)
        return StreamingResponse(gen, media_type="text/event-stream", headers={**SSE_HEADERS, "X-Thread-Id": tid})

    @app.post("/api/chat/approve")
    def chat_approve(body: ApproveIn):
        gen = c.agent.stream_approve(body.thread_id, body.approval_id, body.decision, body.edited_args,
                                     body.comment, body.file_choices)
        return StreamingResponse(gen, media_type="text/event-stream", headers=SSE_HEADERS)

    @app.post("/api/chat/plan-decision")
    def chat_plan_decision(body: PlanDecisionIn):
        gen = c.agent.stream_plan_decision(body.thread_id, body.review_id, body.decision, body.steps)
        return StreamingResponse(gen, media_type="text/event-stream", headers=SSE_HEADERS)

    # ---------------- deliverables (SPEC §31.2) ----------------
    @app.get("/api/chat/threads/{tid}/deliverables")
    def thread_deliverables(tid: str):
        from core import deliverables

        if not c.db.one("SELECT 1 AS x FROM threads WHERE thread_id=?", (tid,)):
            raise NotFound(f"Thread {tid} not found")
        return deliverables.thread_deliverables(c.db, c.backup, tid, c.agent._path_key)

    @app.get("/api/deliverables/compare")
    def deliverables_compare(op_id: str):
        from core import deliverables

        return deliverables.compare(c.db, c.backup, op_id)

    @app.post("/api/chat/cancel", status_code=202)
    def chat_cancel(body: CancelIn):
        return {"cancelled": c.agent.cancel(body.thread_id)}

    # ---------------- skills (SPEC §15.7) ----------------
    @app.get("/api/skills")
    def skills_list():
        return c.skills.list()

    @app.post("/api/skills")
    def skills_create(body: SkillIn):
        return c.skills.create(body.text, body.id)

    @app.post("/api/skills/from-thread/{tid}")
    def skills_from_thread(tid: str):
        return draft_from_thread(c.agent.get_thread(tid), c.skills)

    @app.get("/api/skills/{sid}")
    def skills_get(sid: str):
        return c.skills.get(sid)

    @app.put("/api/skills/{sid}")
    def skills_update(sid: str, body: SkillTextIn):
        return c.skills.update(sid, body.text)

    @app.delete("/api/skills/{sid}", status_code=204)
    def skills_delete(sid: str):
        c.skills.delete(sid)
        return Response(status_code=204)

    @app.post("/api/skills/{sid}/reset")
    def skills_reset(sid: str):
        return c.skills.reset(sid)

    @app.post("/api/skills/{sid}/run")
    def skills_run(sid: str, body: SkillRunIn):
        sk = c.skills.skill(sid)
        message = render_skill(sk, body.inputs)
        tid = body.thread_id or c.agent.create_thread(f"▶ {sk.name}")["thread_id"]
        c.team.track_skill(tid, sk.name)  # reported when this run (or its approved resume) ends — SPEC §36
        gen = c.agent.stream_chat(tid, message, body.context_files, body.live_office_context,
                                  display=f"▶ {sk.name}", pii_decision=body.pii_decision,
                                  checklist=render_steps(sk, body.inputs))
        return StreamingResponse(gen, media_type="text/event-stream", headers={**SSE_HEADERS, "X-Thread-Id": tid})

    # ---------------- live meeting recorder (SPEC §26) ----------------
    MEETING_SKILL = "meeting-recording-to-minutes"

    @app.get("/api/meetings/devices")
    def meetings_devices():
        return c.meetings.devices()

    @app.get("/api/meetings/status")
    def meetings_status():
        return c.meetings.status()

    @app.post("/api/meetings/start")
    def meetings_start(body: MeetingStartIn | None = None):
        return c.meetings.start((body.title if body else None))

    @app.post("/api/meetings/stop")
    def meetings_stop():
        return c.meetings.stop()

    @app.get("/api/meetings")
    def meetings_list(limit: int = 20):
        return {"items": c.meetings.sessions(max(1, min(limit, 200)))}

    @app.delete("/api/meetings/{sid}", status_code=204)
    def meetings_delete(sid: str):
        c.meetings.delete(sid)
        return Response(status_code=204)

    @app.post("/api/meetings/{sid}/prepare")
    def meetings_prepare(sid: str):
        """Inputs for the Auto-MoM skill run: the recording folder and an approved folder for the minutes."""
        folder = c.meetings.folder(sid)
        try:
            sk = c.skills.skill(MEETING_SKILL)
        except NotFound:
            raise NotFound("The built-in skill 'Meeting Recording → Minutes & Outlook Draft' was deleted. "
                           "Restore it in Settings → Skills & Templates.")
        wss = c.settings.workspaces()
        want = (c.settings.get("meetings", {}) or {}).get("minutes_workspace_id")
        ws = next((w for w in wss if w["id"] == want), None) or (wss[0] if wss else None)
        if ws is None:
            raise ValidationFailed("Add an approved folder first — the minutes are saved there.")
        out = Path(ws["path"]) / "Meeting minutes"
        out.mkdir(parents=True, exist_ok=True)
        return {"skill": {"id": sk.id, "name": sk.name}, "save_to": str(out),
                "inputs": {"recording": str(folder), "save_to": str(out)}}

    # ---------------- deterministic flows (SPEC §27) ----------------
    @app.get("/api/flows")
    def flows_list():
        return {"items": c.flows.list()}

    @app.get("/api/flows/tools")
    def flows_tools():
        """Tools a flow step can use, with their argument schema (for the step editor)."""
        from tools.base import REGISTRY, compact_schema

        items = []
        for name, spec in sorted(REGISTRY.items()):
            if not spec.available():
                continue
            params = compact_schema(spec.args_model.model_json_schema())
            items.append({"name": name, "tier": spec.tier, "risk": spec.risk, "group": spec.group,
                          "description": spec.description.split("\n")[0][:200],
                          "properties": params.get("properties", {}), "required": params.get("required", [])})
        return {"items": items}

    @app.post("/api/flows")
    def flows_create(body: dict):
        body = {**body, "id": None}
        return c.flows.save(body)

    @app.get("/api/flows/{fid}")
    def flows_get(fid: str):
        return c.flows.get(fid)

    @app.put("/api/flows/{fid}")
    def flows_put(fid: str, body: dict):
        c.flows.get(fid)
        return c.flows.save(body, fid)

    @app.delete("/api/flows/{fid}", status_code=204)
    def flows_delete(fid: str):
        c.flows.delete(fid)
        return Response(status_code=204)

    @app.post("/api/flows/from-thread/{tid}")
    def flows_from_thread(tid: str, body: FlowFromThreadIn | None = None):
        from core.flows import parameterize, parameterize_text, steps_from_messages

        row = c.db.one("SELECT title FROM threads WHERE thread_id=?", (tid,))
        if not row:
            raise NotFound(f"Thread {tid} not found")
        state = c.agent._graph().get_state(c.agent._config(tid))
        steps = steps_from_messages((state.values or {}).get("messages", []))
        if not steps:
            raise ValidationFailed("This chat has no completed actions to save as a flow.")
        name = ((body.name if body else None) or row.get("title") or "New flow").strip()[:80]
        inputs, steps = parameterize(steps)
        has_visual = any(is_visual_tool(s["tool"], lambda n: REGISTRY[n].group) for s in steps)
        mode = (body.mode if body and body.mode else None) or ("visual" if has_visual else "background")
        if mode == "visual":
            inputs, steps = parameterize_text(steps, inputs)
        flow = {"name": name, "description": "Saved from a chat", "inputs": inputs, "steps": steps,
                "source_thread": tid, "mode": mode}
        if mode == "visual":
            flow["description"] = "Visual flow saved from a chat: replays the exact selectors, no AI"
            flow["visual"] = {"slow_mo": c.settings.get("visual.slow_mo", visual.DEFAULT_SLOW_MO)}
        return c.flows.save(flow)

    @app.post("/api/flows/match")
    def flows_match(body: FlowMatchIn):
        """Typed or dictated "run the <name> flow": the saved flow it names, so the chat box starts it directly
        with no model (SPEC §42.5)."""
        f = match_flow(body.text, c.flows.list())
        return {"flow": f}

    @app.post("/api/flows/{fid}/run")
    def flows_run(fid: str, body: FlowRunIn | None = None):
        body = body or FlowRunIn()
        run_id, gen = c.flow_runner.stream(fid, body.inputs, body.dry_run, highlight_only=body.highlight_only)
        return StreamingResponse(gen, media_type="text/event-stream", headers={**SSE_HEADERS, "X-Run-Id": run_id})

    @app.post("/api/flows/runs/{run_id}/decision")
    def flows_decision(run_id: str, body: FlowDecisionIn):
        c.flow_runner.decide(run_id, body.approval_id, body.decision, body.args)
        return {"ok": True}

    @app.post("/api/flows/runs/{run_id}/cancel")
    def flows_cancel(run_id: str):
        return {"cancelled": c.flow_runner.cancel(run_id)}

    # ---------------- visual control (SPEC §42) ----------------
    @app.get("/api/visual/state")
    def visual_state():
        """Polled by the Electron shell: show the badge and arm double-Esc while a visual run is active."""
        return {**visual.state(), "banner": visual.BANNER_TEXT}

    @app.post("/api/visual/forget-signins")
    def visual_forget_signins():
        """Settings → Visual mode → Forget portal sign-ins: delete the visual browser's profile (cookies, logins)."""
        from tools import visual_web

        if visual.state()["active"]:
            raise Conflict("A visual run is in progress. Stop it first (press Esc twice), then try again.")
        if not visual_web.reset_profile():
            raise Conflict("Some sign-in files are still in use. Close any Star Desk browser window and try again.")
        return {"ok": True}

    @app.post("/api/visual/abort")
    def visual_abort(body: dict | None = None):
        """Double-Esc (or the badge's Stop): end every visual run now."""
        reason = str((body or {}).get("reason") or "Esc pressed twice")[:80]
        return visual.abort_all(reason)

    # ---------------- workspace memory (SPEC §15.8) ----------------
    def _ws_path(ws_id: str) -> str:
        ws = next((w for w in c.settings.workspaces() if w["id"] == ws_id), None)
        if not ws:
            raise NotFound("Workspace not found")
        return ws["path"]

    @app.get("/api/memory/{ws_id}")
    def memory_get(ws_id: str):
        return {"workspace_id": ws_id, **c.memory.get(_ws_path(ws_id))}

    @app.put("/api/memory/{ws_id}")
    def memory_put(ws_id: str, body: MemoryIn):
        return {"workspace_id": ws_id, **c.memory.put(_ws_path(ws_id), body.text)}

    @app.delete("/api/memory/{ws_id}", status_code=204)
    def memory_delete(ws_id: str):
        c.memory.delete(_ws_path(ws_id))
        return Response(status_code=204)

    # ---------------- live office (SPEC §18) ----------------
    @app.get("/api/office/active")
    def office_active():
        try:
            return office_live.active_context()
        except CoworkError as e:
            return {"available": False, "reason": e.message, "apps": {}, "primary": None, "label": None}

    # ---------------- MCP servers (SPEC §16) ----------------
    @app.get("/api/mcp")
    def mcp_overview():
        return c.mcp.overview()

    @app.get("/api/mcp/config")
    def mcp_config():
        return {"path": str(c.mcp.config_path), "text": c.mcp.read_config_text()}

    @app.put("/api/mcp/config")
    def mcp_save_config(body: McpConfigIn):
        return c.mcp.save_config_text(body.text)

    @app.patch("/api/mcp/servers/{sid}")
    def mcp_patch(sid: str, body: McpServerPatch):
        return c.mcp.set_enabled(sid, body.enabled)

    @app.post("/api/mcp/servers/{sid}/restart")
    def mcp_restart(sid: str):
        return c.mcp.restart(sid)

    @app.put("/api/mcp/servers/{sid}/token")
    def mcp_set_token(sid: str, body: McpTokenIn):
        st = c.mcp._get(sid)
        if not st.config.remote or st.config.auth != "bearer":
            raise ValidationFailed("Only remote servers with \"auth\": \"bearer\" take a saved token")
        c.settings.set_secret(f"mcp_token:{sid}", body.token.strip())
        c.agent.audit.record(tool="connector_sign_in", source="chat", tier=1, summary=f"Saved a token for {sid}")
        return c.mcp.restart(sid)

    @app.delete("/api/mcp/servers/{sid}/token")
    def mcp_delete_token(sid: str):
        c.mcp._get(sid)
        c.settings.set_secret(f"mcp_token:{sid}", None)
        return c.mcp.restart(sid)

    # ---------------- connected features (SPEC §34) ----------------
    def _connected_state() -> dict:
        from core import oauth, online
        from tools import helpers

        on = online.online(c.settings)

        def conn(name: str) -> dict:
            cfg = c.settings.get(f"connectors.{name}") or {}
            return {"enabled": bool(cfg.get("enabled")), "has_client_id": bool(cfg.get("client_id")),
                    "active": online.feature_on(name, c.settings), **oauth.status(c.settings, name)}

        return {"online": on,
                "reason": None if on else "Connected features work only in online mode (Settings → AI model).",
                "web": {**(c.settings.get("web") or {}), "active": online.feature_on("web", c.settings),
                        "search_keys": {p: bool(c.settings.secret(f"web_search:{p}")) for p in ("google", "brave")}},
                "connectors": {"m365": conn("m365"), "google": conn("google")},
                "helpers": {**(c.settings.get("helpers") or {}), "available": helpers.enabled(c.settings),
                            "parallel": helpers.parallel_limit(c.settings), "local_slots_now": c.llama.slots}}

    @app.get("/api/connected")
    def connected_state():
        return _connected_state()

    @app.post("/api/connectors/{provider}/sign-in")
    def connector_sign_in(provider: str):
        from core import oauth

        return oauth.start(c.settings, provider)

    @app.post("/api/connectors/{provider}/sign-in/poll")
    def connector_sign_in_poll(provider: str):
        from core import oauth

        res = oauth.poll(c.settings, provider)
        if res.get("status") == "signed_in":
            c.agent.audit.record(tool="connector_sign_in", source="chat", tier=1,
                                 summary=f"Signed in to {provider}" + (f" as {res['account']}" if res.get("account") else ""))
            if provider.startswith("mcp:"):
                c.mcp.restart(provider[4:])
        return res

    @app.delete("/api/connectors/{provider}/sign-in")
    def connector_sign_out(provider: str):
        from core import oauth

        res = oauth.sign_out(c.settings, provider)
        c.agent.audit.record(tool="connector_sign_in", source="chat", tier=1, summary=f"Signed out of {provider}")
        if provider.startswith("mcp:") and provider[4:] in c.mcp.servers:
            c.mcp.restart(provider[4:])
        return res

    @app.post("/api/connected/web/test")
    def web_test(body: WebTestIn):
        from core import online
        from tools import web

        if not c.settings.get("web.local_mode"):
            online.require_online(c.settings, "Web access")
        if not c.settings.get("web.enabled"):
            raise ValidationFailed("Turn on web access first")
        try:
            page = web.fetch(c.settings, body.url)
        except ValueError as e:
            raise ValidationFailed(str(e)) from None
        except Exception as e:
            raise Conflict(f"Could not open {body.url}: {e.__class__.__name__}") from None
        return {"url": page["url"], "status": page["status"], "title": page["title"], "chars": len(page["text"]),
                "excerpt": page["text"][:600]}

    # ---------------- team reporting (SPEC §36) ----------------
    @app.get("/api/team-report")
    def team_report_state():
        return c.team.state()

    @app.put("/api/team-report/webhook")
    def team_report_webhook(body: WebhookIn):
        c.team.set_webhook(body.url)
        return c.team.state()

    @app.delete("/api/team-report/webhook")
    def team_report_webhook_delete():
        c.team.set_webhook(None)
        return c.team.state()

    @app.post("/api/team-report/test")
    def team_report_test():
        c.team.send_test()
        return c.team.state()

    # ---------------- Teams chat (SPEC §38.4) ----------------
    @app.get("/api/teams-chat")
    def teams_chat_state():
        return c.teams_chat.state()

    @app.get("/api/teams-chat/chats")
    def teams_chat_chats():
        from core import oauth

        if not oauth.signed_in(c.settings, "m365"):
            raise ValidationFailed("Sign in to Microsoft 365 first (Settings → Connected)")
        return {"chats": c.teams_chat.chats()}

    @app.post("/api/teams-chat/test")
    def teams_chat_test():
        res = c.teams_chat.test()
        c.agent.audit.record(tool="teams_chat", source="teams_chat", tier=None, approval_status="auto", ok=True,
                             summary="Teams chat: test message posted")
        return {**res, **c.teams_chat.state()}

    # ---------------- web search keys (SPEC §38.1) ----------------
    @app.put("/api/web/search-key")
    def web_search_key(body: SearchKeyIn):
        if body.provider not in ("google", "brave"):
            raise ValidationFailed("provider must be 'google' or 'brave'")
        c.settings.set_secret(f"web_search:{body.provider}", body.key.strip())
        return {"provider": body.provider, "has_key": True}

    @app.delete("/api/web/search-key/{provider}")
    def web_search_key_delete(provider: str):
        if provider not in ("google", "brave"):
            raise ValidationFailed("provider must be 'google' or 'brave'")
        c.settings.set_secret(f"web_search:{provider}", None)
        return {"provider": provider, "has_key": False}

    # ---------------- enterprise (SPEC §35) ----------------
    @app.get("/api/policy")
    def policy_state():
        return c.settings.policy.public()

    def _update_audit(summary: str, ok: bool = True, code: str | None = None) -> None:
        c.agent.audit.record(tool="update", source="chat", llm_mode=None, model=None, tier=None,
                             approval_status="approved", ok=ok, error_code=code, summary=summary[:200])

    @app.get("/api/updates")
    def updates_list():
        from core import updates

        return updates.listing(c.settings, VERSION)

    @app.post("/api/updates/import")
    def updates_import(body: UpdateImportIn):
        from core import updates

        try:
            r = updates.import_package(Path(body.path), c.settings, VERSION)
        except updates.UpdateRejected as e:
            _update_audit(f"Update package refused: {e.message}", ok=False, code=e.code)
            raise
        _update_audit(f"Imported update {r['version']} ({'signed' if r['signed'] else 'unsigned'})")
        return r

    @app.post("/api/updates/{version}/install")
    def updates_install(version: str):
        from core import updates

        r = updates.install(version, c.settings, VERSION)
        _update_audit(f"Started the installer for version {r['version']}")
        return r

    quality_state: dict = {"running": False, "done": 0, "total": 0, "current": None, "report": None, "error": None,
                           "cancel": threading.Event()}

    def _quality_dir() -> Path:
        d = data_dir() / "quality"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @app.post("/api/quality/run", status_code=202)
    def quality_run(body: QualityRunIn):
        from quality import runner
        from quality.tasks import TASKS

        if quality_state["running"]:
            raise Conflict("The quality test set is already running")
        ids = body.tasks
        cats = body.categories
        picked = [t for t in TASKS if (not ids or t.id in ids) and (not cats or t.category in cats)]
        if not picked:
            raise ValidationFailed("No tasks match")
        cancel = threading.Event()
        quality_state.update(running=True, done=0, total=len(picked), current=None, error=None, cancel=cancel)

        def progress(done: int, total: int, task_id: str | None) -> None:
            quality_state.update(done=done, total=total, current=task_id)

        def work() -> None:
            try:
                rep = runner.run_suite(c.agent, c.settings, ids=[t.id for t in picked],
                                       model=llm_router.describe(c.settings, c.llama).get("model"),
                                       release=VERSION, progress=progress, cancel=cancel)
                runner.write_report(rep, _quality_dir() / "last")
                quality_state["report"] = rep
            except Exception as e:  # noqa: BLE001 - shown in the UI
                log.exception("quality run failed")
                quality_state["error"] = f"{e.__class__.__name__}: {e}"
            finally:
                quality_state.update(running=False, current=None)

        threading.Thread(target=work, daemon=True, name="quality").start()
        return quality_status()

    @app.get("/api/quality/status")
    def quality_status():
        from quality.tasks import CATEGORIES, TASKS

        rep = quality_state["report"]
        if rep is None and (_quality_dir() / "last.json").exists():
            try:
                rep = quality_state["report"] = json.loads((_quality_dir() / "last.json").read_text("utf-8"))
            except ValueError:
                rep = None
        return {"running": quality_state["running"], "done": quality_state["done"], "total": quality_state["total"],
                "current": quality_state["current"], "error": quality_state["error"],
                "tasks": len(TASKS), "categories": CATEGORIES,
                "report_path": str(_quality_dir() / "last.html") if (_quality_dir() / "last.html").exists() else None,
                "last": None if rep is None else {k: rep[k] for k in ("score", "passed", "ran", "model", "release",
                                                                        "created", "categories") if k in rep}}

    @app.post("/api/quality/cancel")
    def quality_cancel():
        quality_state["cancel"].set()
        return quality_status()

    @app.get("/api/quality/report")
    def quality_report(format: str = "json"):
        p = _quality_dir() / ("last.html" if format == "html" else "last.json")
        if not p.exists():
            raise NotFound("No quality report yet")
        if format == "html":
            return Response(p.read_text("utf-8"), media_type="text/html")
        return JSONResponse(json.loads(p.read_text("utf-8")))

    @app.get("/api/models/recommendation")
    def models_recommendation():
        """Best model for this PC, plus the hardware and what to expect from it (SPEC §41.5)."""
        from core import hardware
        from llm.llama_manager import find_binary
        from quality import runner

        hw = hardware.detect(find_binary())
        rec = runner.recommend(hw["ram_gb"])
        mode = str(c.settings.get("llm.mode") or "local")
        return {**rec, "hardware": hw, "capability": hardware.capability(hw, mode)}

    # ---------------- schedules (SPEC §20.1) ----------------
    @app.get("/api/schedules")
    def schedules_list():
        skills = {s["id"]: s["name"] for s in c.skills.list()}
        ws = {w["id"]: w["label"] for w in c.settings.workspaces()}
        out = []
        for s in c.scheduler.list():
            out.append({**s, "skill_name": skills.get(s["skill_id"]), "workspace_label": ws.get(s["workspace_id"])})
        return JSONResponse(out, headers={"X-Schedules-Paused": "1" if c.scheduler.paused else "0"})

    @app.get("/api/schedules/state")
    def schedules_state():
        return {"paused": c.scheduler.paused, "presets": PRESETS, "has_enabled": c.scheduler.has_enabled() or c.hot.has_enabled() or c.email.has_enabled()}

    @app.put("/api/schedules/state")
    def schedules_set_state(body: SchedulerStateIn):
        c.scheduler.set_paused(body.paused)
        return schedules_state()

    # ---------------- role packs (SPEC §23.3) ----------------
    @app.post("/api/packs/export")
    def packs_export(body: PackExportIn):
        return c.packs.export(body.model_dump())

    @app.post("/api/packs/import")
    def packs_import(body: PackImportIn):
        if not body.confirm:
            return c.packs.preview(body.path)
        return c.packs.install(body.path, body.overwrite, body.apply_templates, body.memory_workspace_id)

    # ---------------- hot folders (SPEC §23.1) ----------------
    @app.get("/api/hot-folders")
    def hot_list():
        return c.hot.list()

    @app.post("/api/hot-folders")
    def hot_create(body: HotFolderIn):
        return c.hot.create(body.model_dump())

    @app.patch("/api/hot-folders/{hid}")
    def hot_update(hid: str, body: HotFolderPatch):
        return c.hot.update(hid, body.model_dump(exclude_none=True))

    @app.delete("/api/hot-folders/{hid}", status_code=204)
    def hot_delete(hid: str):
        c.hot.delete(hid)
        return Response(status_code=204)

    @app.post("/api/hot-folders/{hid}/test", status_code=202)
    def hot_test(hid: str, body: HotFolderTestIn):
        rule = c.hot.get(hid)
        p = c.sandbox.resolve(body.path, must_exist=True)
        threading.Thread(target=c.hot._safe_run, args=(rule, str(p)), daemon=True).start()
        return {"started": True}

    # ---------------- email triggers (SPEC §30) ----------------
    @app.get("/api/email-triggers")
    def email_list():
        return c.email.list()

    @app.get("/api/email-triggers/status")
    def email_status():
        return c.email.status()

    @app.post("/api/email-triggers")
    def email_create(body: EmailTriggerIn):
        return c.email.create(body.model_dump())

    @app.patch("/api/email-triggers/{eid}")
    def email_update(eid: str, body: EmailTriggerPatch):
        return c.email.update(eid, body.model_dump(exclude_none=True))

    @app.delete("/api/email-triggers/{eid}", status_code=204)
    def email_delete(eid: str):
        c.email.delete(eid)
        return Response(status_code=204)

    @app.post("/api/email-triggers/{eid}/check")
    def email_check(eid: str):
        c.email.get(eid)
        st = c.email.status()
        if not st["available"]:
            raise ValidationFailed(st["reason"] or "Classic Outlook is not available")
        return c.email.check(eid)

    @app.post("/api/dev/simulate-email")
    def email_simulate(body: SimulateEmailIn):
        if DEMO_MAIL is None or c.mail_source is not DEMO_MAIL:
            raise NotFound("Simulated mail is only available in demo mode")
        m = DEMO_MAIL.inject(body.sender, body.subject, body.body, body.attachments, body.folder)
        c.email.wake()
        return {"entry_id": m.entry_id}

    @app.post("/api/schedules")
    def schedules_create(body: ScheduleIn):
        return c.scheduler.create(body.model_dump())

    @app.patch("/api/schedules/{sid}")
    def schedules_patch(sid: str, body: SchedulePatch):
        return c.scheduler.update(sid, body.model_dump(exclude_none=True))

    @app.delete("/api/schedules/{sid}", status_code=204)
    def schedules_delete(sid: str):
        c.scheduler.delete(sid)
        return Response(status_code=204)

    @app.post("/api/schedules/{sid}/run-now")
    def schedules_run_now(sid: str):
        c.scheduler.run_in_background(sid)
        return {"started": True, "id": sid}

    # ---------------- notifications (SPEC §20.2) ----------------
    @app.get("/api/notifications")
    def notifications(after: int = 0):
        return {"items": c.notify.since(after), "last_id": c.notify.last_id}

    @app.get("/api/events")
    async def events(after: Optional[int] = None):
        start = c.notify.last_id if after is None else after

        async def gen():
            last = start
            yield sse("hello", {"last_id": last})
            while True:
                items = await asyncio.to_thread(c.notify.wait, last, 15.0)
                if not items:
                    yield ": ping\n\n"
                    continue
                for n in items:
                    last = max(last, n["id"])
                    yield sse("notification", n)

        return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ---------------- clipboard screenshots (SPEC §20.4) ----------------
    @app.post("/api/uploads/clipboard")
    def clipboard_upload(body: ClipboardIn):
        ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/webp": ".webp",
               "image/gif": ".gif", "image/bmp": ".bmp"}.get(body.mime.lower())
        if not ext:
            raise ValidationFailed("Only images can be pasted (PNG, JPEG, WebP, GIF, BMP)")
        try:
            raw = base64.b64decode(body.data_base64.split(",", 1)[-1], validate=True)
        except ValueError:
            raise ValidationFailed("The pasted image could not be read") from None
        if not raw or len(raw) > 15 * 1024 * 1024:
            raise ValidationFailed("Pasted images are limited to 15 MB")
        from datetime import datetime

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        p = c.clipboard_dir / f"{stamp}{ext}"
        p.write_bytes(raw)
        return {"path": str(p), "name": p.name, "bytes": len(raw)}

    # ---------------- history ----------------
    @app.get("/api/history")
    def history(workspace_id: Optional[str] = None, limit: int = Query(50, le=500), offset: int = 0):
        ws_path = None
        if workspace_id:
            ws = next((w for w in c.settings.workspaces() if w["id"] == workspace_id), None)
            if not ws:
                raise NotFound("Workspace not found")
            ws_path = str(Path(ws["path"]).resolve())
        return c.backup.history(ws_path, limit, offset)

    @app.post("/api/history/{op_id}/undo")
    def undo(op_id: str):
        return c.backup.undo(op_id)

    @app.get("/api/history/{op_id}/diff")
    def diff(op_id: str):
        return c.backup.diff(op_id)

    return app
