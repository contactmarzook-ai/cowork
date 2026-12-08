"""Hot folders: run a skill when a new file lands in a watched folder (SPEC §23.1).

The watchdog observer only *reports* events; ``HotFolders`` decides what to do with them:

* ignore temp / lock / hidden files and files that do not match the rule's pattern;
* debounce — every new event for a path restarts its timer (OneDrive and browsers write in steps);
* wait until the file is unlocked and its size stopped changing, then run the skill once.

``feed`` / ``process_due`` take an explicit clock so tests can drive them without real time.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from core.errors import NotFound, ValidationFailed

log = logging.getLogger(__name__)

MAX_WAIT_S = 600  # give up on a file that stays locked/growing this long
POLL_S = 0.5
IGNORE_PREFIXES = ("~$", ".~lock", "~lock.")
IGNORE_SUFFIXES = (".tmp", ".part", ".crdownload", ".download", ".partial", ".~tmp")
IGNORE_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS hot_folders (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, folder_path TEXT NOT NULL, glob_pattern TEXT NOT NULL DEFAULT '*',
  skill_id TEXT NOT NULL, workspace_id TEXT, inputs_json TEXT NOT NULL DEFAULT '{}', enabled INTEGER NOT NULL DEFAULT 1,
  debounce_seconds REAL NOT NULL DEFAULT 3, last_triggered_at TEXT, last_status TEXT, last_thread_id TEXT,
  last_file TEXT, created_at TEXT
);
"""


def is_ignored(path: str | Path) -> bool:
    """Temporary Office/sync/download files, hidden files and Star Desk's own backup folder."""
    p = Path(path)
    name = p.name.lower()
    if not name or name in IGNORE_NAMES or name.startswith(".") or name.endswith("~"):
        return True
    if any(p.name.startswith(x) for x in IGNORE_PREFIXES) or name.endswith(IGNORE_SUFFIXES):
        return True
    return any(part.lower() == ".cowork_history" for part in p.parts)


def _patterns(glob: str) -> list[str]:
    return [g.strip() for g in (glob or "*").split(";") if g.strip()] or ["*"]


def recursive(glob: str) -> bool:
    return any(g.startswith("**/") or "/" in g for g in _patterns(glob))


def matches(folder: str | Path, path: str | Path, glob: str) -> bool:
    try:
        rel = Path(path).resolve().relative_to(Path(folder).resolve())
    except (ValueError, OSError):
        return False
    rel_s = rel.as_posix()
    for g in _patterns(glob):
        g_low = g.lower()
        if g_low.startswith("**/"):
            if fnmatch.fnmatch(Path(rel_s).name.lower(), g_low[3:]):
                return True
        elif "/" not in rel_s and fnmatch.fnmatch(rel_s.lower(), g_low):
            return True
    return False


def is_locked(path: str | Path) -> bool:
    """True while another process holds the file (Windows sharing violation) or it cannot be opened."""
    try:
        if sys.platform == "win32":
            fd = os.open(str(path), os.O_RDWR | getattr(os, "O_BINARY", 0))
            os.close(fd)
        else:
            with open(path, "rb"):
                pass
        return False
    except OSError:
        return True


@dataclass
class _Pending:
    rule_id: str
    path: str
    due: float
    first_seen: float
    size: int | None = None


@dataclass
class HotFolders:
    """CRUD + event handling. ``run_fn(rule, file_path) -> (thread_id, status, message)`` runs the skill."""

    db: Any
    settings: Any
    run_fn: Callable[[dict, str], tuple[str | None, str, str]]
    notify: Any = None
    validate: Callable[[dict], None] | None = None
    lock_check: Callable[[str], bool] = is_locked
    clock: Callable[[], float] = time.monotonic
    pending: dict[tuple[str, str], _Pending] = field(default_factory=dict)
    running: set[str] = field(default_factory=set)
    _done: dict[tuple[str, str], tuple[int, float]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _run_locks: dict[str, threading.Lock] = field(default_factory=dict)
    _observer: Any = None
    _worker: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    _started: bool = False

    def __post_init__(self) -> None:
        self.db.script(SCHEMA)

    # ---- CRUD -----------------------------------------------------------
    def _row(self, hid: str) -> dict:
        r = self.db.one("SELECT * FROM hot_folders WHERE id=?", (hid,))
        if not r:
            raise NotFound(f"Hot folder {hid} not found")
        return r

    def public(self, r: dict) -> dict:
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        try:
            d["inputs"] = json.loads(d.pop("inputs_json") or "{}")
        except ValueError:
            d["inputs"] = {}
        d["running"] = d["id"] in self.running
        d["exists"] = Path(d["folder_path"]).is_dir()
        return d

    def list(self) -> list[dict]:
        return [self.public(r) for r in self.db.query("SELECT * FROM hot_folders ORDER BY created_at")]

    def get(self, hid: str) -> dict:
        return self.public(self._row(hid))

    def _workspace_for(self, folder: Path) -> dict:
        for w in self.settings.workspaces():
            try:
                root = Path(w["path"]).resolve()
                folder.resolve().relative_to(root)
                return w
            except (ValueError, OSError):
                continue
        raise ValidationFailed("The folder must be inside an approved workspace")

    def _clean(self, rec: dict) -> dict:
        name = str(rec.get("name") or "").strip()[:120]
        if not name:
            raise ValidationFailed("Give the hot folder a name")
        folder = Path(str(rec.get("folder_path") or "")).expanduser()
        if not str(rec.get("folder_path") or "").strip() or not folder.is_dir():
            raise ValidationFailed("Pick a folder that exists")
        ws = self._workspace_for(folder)
        glob = str(rec.get("glob_pattern") or "*").strip()[:200] or "*"
        try:
            deb = float(rec.get("debounce_seconds") if rec.get("debounce_seconds") is not None else 3)
        except (TypeError, ValueError):
            raise ValidationFailed("debounce_seconds must be a number") from None
        if not 1 <= deb <= 300:
            raise ValidationFailed("Debounce must be between 1 and 300 seconds")
        out = {"name": name, "folder_path": str(folder.resolve()), "glob_pattern": glob,
               "skill_id": str(rec.get("skill_id") or ""), "workspace_id": ws["id"],
               "inputs": dict(rec.get("inputs") or {}), "enabled": bool(rec.get("enabled", True)),
               "debounce_seconds": deb}
        if self.validate:
            self.validate(out)
        return out

    def create(self, body: dict) -> dict:
        rec = self._clean(body)
        hid = "hot_" + uuid.uuid4().hex[:10]
        self.db.execute(
            "INSERT INTO hot_folders(id,name,folder_path,glob_pattern,skill_id,workspace_id,inputs_json,enabled,"
            "debounce_seconds,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (hid, rec["name"], rec["folder_path"], rec["glob_pattern"], rec["skill_id"], rec["workspace_id"],
             json.dumps(rec["inputs"]), int(rec["enabled"]), rec["debounce_seconds"],
             time.strftime("%Y-%m-%dT%H:%M:%S")))
        self.rearm()
        return self.get(hid)

    def update(self, hid: str, body: dict) -> dict:
        cur = self.get(hid)
        keys = ("name", "folder_path", "glob_pattern", "skill_id", "inputs", "enabled", "debounce_seconds")
        rec = self._clean({**cur, **{k: v for k, v in body.items() if k in keys and v is not None}})
        self.db.execute(
            "UPDATE hot_folders SET name=?,folder_path=?,glob_pattern=?,skill_id=?,workspace_id=?,inputs_json=?,"
            "enabled=?,debounce_seconds=? WHERE id=?",
            (rec["name"], rec["folder_path"], rec["glob_pattern"], rec["skill_id"], rec["workspace_id"],
             json.dumps(rec["inputs"]), int(rec["enabled"]), rec["debounce_seconds"], hid))
        self.rearm()
        return self.get(hid)

    def delete(self, hid: str) -> None:
        self._row(hid)
        self.db.execute("DELETE FROM hot_folders WHERE id=?", (hid,))
        with self._lock:
            for k in [k for k in self.pending if k[0] == hid]:
                self.pending.pop(k, None)
        self.rearm()

    def has_enabled(self) -> bool:
        return bool(self.db.one("SELECT 1 AS x FROM hot_folders WHERE enabled=1"))

    # ---- events ---------------------------------------------------------
    @property
    def paused(self) -> bool:
        return bool(self.settings.get("scheduler.paused", False))

    def feed(self, rule: dict, path: str, now: float | None = None) -> bool:
        """An event for ``path`` under ``rule``. Returns True if the file is (re)scheduled."""
        if self.paused or not rule.get("enabled") or is_ignored(path):
            return False
        if not matches(rule["folder_path"], path, rule["glob_pattern"]):
            return False
        now = self.clock() if now is None else now
        key = (rule["id"], str(Path(path)))
        with self._lock:
            p = self.pending.get(key)
            due = now + float(rule.get("debounce_seconds") or 3)
            if p:
                p.due = due  # debounce: every new event restarts the timer
            else:
                self.pending[key] = _Pending(rule["id"], str(Path(path)), due, now)
        return True

    def process_due(self, now: float | None = None) -> list[tuple[str, str]]:
        """Check pending files whose timer expired; return the (rule_id, path) pairs that were triggered."""
        now = self.clock() if now is None else now
        fired: list[tuple[str, str]] = []
        with self._lock:
            due = [p for p in self.pending.values() if p.due <= now]
        for p in due:
            key = (p.rule_id, p.path)
            try:
                rule = self.get(p.rule_id)
            except NotFound:
                self.pending.pop(key, None)
                continue
            path = Path(p.path)
            if not path.is_file() or is_ignored(path):
                self.pending.pop(key, None)
                continue
            try:
                st = path.stat()
            except OSError:
                self.pending.pop(key, None)
                continue
            deb = float(rule.get("debounce_seconds") or 3)
            if self.lock_check(str(path)) or p.size != st.st_size:
                if now - p.first_seen > MAX_WAIT_S:
                    log.warning("hot folder %s: %s stayed locked/growing; skipped", rule["name"], path)
                    self.pending.pop(key, None)
                    continue
                p.size, p.due = st.st_size, now + min(deb, 5.0)  # check again shortly
                continue
            self.pending.pop(key, None)
            sig = (st.st_size, st.st_mtime)
            if self._done.get(key) == sig:  # same file, already processed
                continue
            self._done[key] = sig
            fired.append(key)
            self._start(rule, str(path))
        return fired

    # ---- running --------------------------------------------------------
    def _start(self, rule: dict, path: str) -> None:
        threading.Thread(target=self._safe_run, args=(rule, path), name=f"hot-{rule['id']}", daemon=True).start()

    def _safe_run(self, rule: dict, path: str) -> None:
        try:
            self.run(rule["id"], path)
        except Exception:
            log.exception("hot folder %s", rule.get("id"))

    def run(self, hid: str, path: str) -> dict:
        """Run the rule's skill on ``path`` now (blocking; runs of one rule are serialized)."""
        rule = self.get(hid)
        lock = self._run_locks.setdefault(hid, threading.Lock())
        with lock:
            self.running.add(hid)
            self.db.execute("UPDATE hot_folders SET last_triggered_at=?, last_status='running', last_file=? WHERE id=?",
                            (time.strftime("%Y-%m-%dT%H:%M:%S"), path, hid))
            try:
                tid, status, message = self.run_fn(rule, path)
            except Exception as e:
                log.exception("hot folder run failed")
                tid, status, message = None, "failed", str(getattr(e, "message", e))
            finally:
                self.running.discard(hid)
        label = status if status != "failed" else f"failed: {message}"[:300]
        self.db.execute("UPDATE hot_folders SET last_status=?, last_thread_id=? WHERE id=?", (label, tid, hid))
        name = Path(path).name
        if self.notify:
            if status == "needs_approval":
                self.notify.publish("approval", f"📂 {rule['name']} needs your approval", message, tid,
                                    hot_folder_id=hid)
            elif status == "failed":
                self.notify.publish("failed", f"📂 {rule['name']} failed on {name}", message, tid, hot_folder_id=hid)
            else:
                self.notify.publish("done", f"📂 {rule['name']} processed {name}", message or "Done", tid,
                                    hot_folder_id=hid)
        return {"thread_id": tid, "status": status, "message": message}

    # ---- watchdog -------------------------------------------------------
    def start(self) -> None:
        self._stop.clear()
        self._started = True
        self.rearm()
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, name="hot-folders", daemon=True)
            self._worker.start()

    def _loop(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                self.process_due()
            except Exception:
                log.exception("hot folder check failed")

    def rearm(self) -> None:
        """(Re)create the observer for the enabled rules. Called on start and after every change."""
        if not self._started:
            return  # not started yet (CRUD before startup, tests)
        self._stop_observer()
        rules = [r for r in self.list() if r["enabled"] and r["exists"]]
        if not rules:
            return
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            log.warning("watchdog is not installed; hot folders are inactive")
            return
        mgr = self

        class Handler(FileSystemEventHandler):
            def __init__(self, rule: dict):
                self.rule = rule

            def on_created(self, event):  # noqa: D401
                if not event.is_directory:
                    mgr.feed(self.rule, event.src_path)

            def on_moved(self, event):
                if not event.is_directory:
                    mgr.feed(self.rule, event.dest_path)

            def on_modified(self, event):  # keeps a pending file's timer alive while it is written
                if not event.is_directory and (self.rule["id"], str(Path(event.src_path))) in mgr.pending:
                    mgr.feed(self.rule, event.src_path)

        obs = Observer()
        for r in rules:
            try:
                obs.schedule(Handler(r), r["folder_path"], recursive=recursive(r["glob_pattern"]))
            except Exception:
                log.exception("cannot watch %s", r["folder_path"])
        obs.daemon = True
        obs.start()
        self._observer = obs

    def _stop_observer(self) -> None:
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=5)
            except Exception:
                pass
            self._observer = None

    def stop(self) -> None:
        self._stop.set()
        self._started = False
        self._stop_observer()


def run_hot_folder(agent, skills, settings, rule: dict, path: str) -> tuple[str | None, str, str]:
    """Run a hot folder's skill on one new file: the file fills the skill's first input; Tier 2 auto-approved."""
    from core.scheduler import parse_sse
    from core.skills import render

    sk = skills.skill(rule["skill_id"])
    inputs = dict(rule.get("inputs") or {})
    if sk.inputs:
        inputs[sk.inputs[0]["name"]] = path
    message = render(sk, inputs) + f"\n\nNew file: {path}"
    ws = next((w for w in settings.workspaces() if w["id"] == rule.get("workspace_id")), None)
    if ws:
        message += f"\nWork in: {ws['path']}"
    title = f"📂 {rule['name']}: {Path(path).name}"
    tid = agent.create_thread(title)["thread_id"]
    status, msg = "ok", ""
    from core.skills import render_steps

    for chunk in agent.stream_chat(tid, message, display=title, auto_tier2=True, source="hot_folder",
                                   checklist=render_steps(sk, inputs)):
        for ev, data in parse_sse(chunk):
            if ev == "approval.required":
                acts = data.get("actions") or []
                status = "needs_approval"
                msg = "; ".join(a.get("title", "") for a in acts)[:300] or "A risky step is waiting for you"
            elif ev == "error":
                status, msg = "failed", data.get("message") or "error"
            elif ev == "message.final" and status == "ok":
                msg = (data.get("text") or "")[:300]
    return tid, status, msg
