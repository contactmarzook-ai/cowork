"""Team reporting (SPEC §36): job results — never chats — posted to the organisation's Teams channel.

Jobs (schedules, hot folders, email triggers, flows, ▶ Run of a skill) call :meth:`TeamReporter.report` when they
finish. Reports go into a SQLite outbox; one sender thread posts them (batched, rate-limited, retried with backoff)
so a job never waits for Teams and nothing is lost while the PC is offline.
"""
from __future__ import annotations

import getpass
import json
import logging
import platform
import re
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from core.errors import ValidationFailed

log = logging.getLogger(__name__)

SOURCES = ("schedule", "hot_folder", "email_trigger", "flow", "skill")
SECRET = "team_report:webhook"
MIN_GAP_S = 2.0
BATCH = 10
KEEP_DAYS = 7
BACKOFF_START, BACKOFF_MAX = 30.0, 3600.0
FIELD_MAX = 300
TRANSPORT = None  # tests: an httpx transport

SCHEMA = """
CREATE TABLE IF NOT EXISTS team_report_outbox (
  id TEXT PRIMARY KEY, created_at TEXT NOT NULL, not_before TEXT NOT NULL, thread_id TEXT, kind TEXT NOT NULL,
  record_json TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_try_at TEXT NOT NULL, last_error TEXT
);
CREATE INDEX IF NOT EXISTS ix_team_report_due ON team_report_outbox(next_try_at);
-- jobs that wait for an approval: their final result is reported when the approved run finishes
CREATE TABLE IF NOT EXISTS team_report_jobs (thread_id TEXT PRIMARY KEY, created_at TEXT NOT NULL,
  record_json TEXT NOT NULL);
"""

STATUS = {"success": ("✅", "Success", "Good"), "failed": ("❌", "Failed", "Attention"),
          "waiting": ("⏸️", "Waiting for approval", "Warning"), "stopped": ("⏹️", "Stopped", "Default"),
          "test": ("🧪", "Test message", "Accent")}
SOURCE_LABEL = {"schedule": "Schedule", "hot_folder": "Hot folder", "email_trigger": "Email trigger",
                "flow": "Flow", "skill": "Skill run", "test": "Test"}
WORKFLOW_HOSTS = (".logic.azure.com", ".powerplatform.com", ".powerautomate.com")
LEGACY_HOSTS = (".webhook.office.com",)
TEST_HOSTS = ("localhost", "127.0.0.1")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.isoformat(timespec="seconds")


def normalize_status(status: str) -> str:
    s = (status or "").lower()
    if s in ("ok", "done", "completed", "success", "succeeded"):
        return "success"
    if s in ("needs_approval", "waiting", "paused"):
        return "waiting"
    if s in ("cancelled", "canceled", "stopped"):
        return "stopped"
    return "failed"


def url_kind(url: str) -> str:
    """'workflow' (Adaptive Card) or 'legacy' (MessageCard); raises for anything else."""
    p = urlparse((url or "").strip())
    host = (p.hostname or "").lower()
    if host in TEST_HOSTS:
        if p.scheme not in ("http", "https"):
            raise ValidationFailed("The webhook address must start with https://")
        return "legacy" if "/webhook" in p.path or "IncomingWebhook" in p.path else "workflow"
    if p.scheme != "https":
        raise ValidationFailed("The webhook address must start with https://")
    if host == "outlook.office.com" and p.path.startswith("/webhook") or host.endswith(LEGACY_HOSTS):
        return "legacy"
    if host.endswith(WORKFLOW_HOSTS):
        return "workflow"
    raise ValidationFailed("This is not a Teams webhook address. Use the URL from the Teams Workflows template "
                           "\"Post to a channel when a webhook request is received\" (or a legacy Incoming Webhook).")


_SEP = r"[\\/]"
_SEG = r"[^\\/:*?\"<>|\r\n]+"
# a full path to a file (spaces allowed inside folder and file names) — not URLs, not "3/4"
_PATH = re.compile(rf"(?<![\w:/\\])(?:[A-Za-z]:{_SEP}|\\\\|/)(?:{_SEG}{_SEP})+({_SEG}?\.[A-Za-z0-9]{{1,6}})\b")
_DIR = re.compile(rf"(?<![\w:/\\])(?:[A-Za-z]:{_SEP}|\\\\|/)(?:[^\\/:*?\"<>|\r\n\s]+{_SEP})+([^\\/:*?\"<>|\r\n\s]+)")
_NAME = re.compile(r"(?<![\w.\[])[\w\-&']+\.(xlsx|xlsm|xls|csv|docx|doc|pdf|pptx|ppt|txt|md|msg|eml|zip|json|xml|png|jpe?g)\b",
                   re.I)


def _type_of(name: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else "file"
    return f"[.{ext} file]"


def scrub(text: Any, hide_names: bool = False) -> str:
    """Full paths become file names (or, with ``hide_names``, file types); then the support-bundle redaction."""
    from core.support_bundle import redact

    t = " ".join(str(text or "").split())
    t = _PATH.sub(lambda m: _type_of(m.group(1)) if hide_names else m.group(1), t)
    t = _DIR.sub(lambda m: m.group(1), t)
    if hide_names:
        t = _NAME.sub(lambda m: _type_of(m.group(0)), t)
    return redact(t)


def _clip(text: Any, n: int = FIELD_MAX, hide_names: bool = False) -> str:
    t = scrub(text, hide_names)
    return t if len(t) <= n else t[: n - 1] + "…"


def _files(outputs: list[str], hide: bool) -> str:
    names = [Path(o).name for o in outputs if o]
    if not names:
        return ""
    if hide:
        kinds: dict[str, int] = {}
        for n in names:
            ext = Path(n).suffix.lower() or "(no type)"
            kinds[ext] = kinds.get(ext, 0) + 1
        return ", ".join(f"{c} {e} file{'s' if c > 1 else ''}" for e, c in sorted(kinds.items()))
    shown = names[:5]
    return ", ".join(shown) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


def _duration(ms: int | None) -> str:
    if ms is None:
        return "—"
    s = max(0, round(ms / 1000))
    return f"{s // 60} min {s % 60} s" if s >= 60 else f"{s} s"


# ---------------------------------------------------------------------------
# payloads
# ---------------------------------------------------------------------------
def _facts(r: dict) -> list[tuple[str, str]]:
    f = [("PC", r["pc"]), ("Task", f"{r['task']} ({SOURCE_LABEL.get(r['source'], r['source'])})")]
    if r.get("trigger"):
        f.append(("Started by", r["trigger"]))
    f.append(("Result", " ".join(STATUS[r["status"]][:2])))
    if r.get("brief"):
        f.append(("Brief", r["brief"]))
    if r["status"] == "failed":
        f.append(("Reason", f"{r.get('error_code') or 'FAILED'} – {r.get('reason') or 'no reason given'}"))
    f.append(("When", f"{r['started_at']} · took {_duration(r.get('duration_ms'))}"))
    return f


def _title(records: list[dict], pc: str) -> str:
    if len(records) == 1:
        r = records[0]
        return f"{STATUS[r['status']][0]} {r['task']} — {STATUS[r['status']][1]}"
    bad = sum(1 for r in records if r["status"] == "failed")
    return f"{len(records)} job results from {pc}" + (f" ({bad} failed)" if bad else "")


def adaptive_card(records: list[dict]) -> dict:
    pc = records[0]["pc"]
    body: list[dict] = [{"type": "TextBlock", "text": _title(records, pc), "weight": "Bolder", "size": "Medium",
                         "wrap": True}]
    for i, r in enumerate(records):
        if len(records) > 1:
            body.append({"type": "TextBlock", "text": f"{STATUS[r['status']][0]} **{r['task']}**",
                         "color": STATUS[r["status"]][2], "wrap": True, "separator": i > 0, "spacing": "Medium"})
        body.append({"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in _facts(r)]})
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
            "version": "1.4", "body": body, "msteams": {"width": "Full"}}
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                                "contentUrl": None, "content": card}]}


def message_card(records: list[dict]) -> dict:
    pc = records[0]["pc"]
    worst = "failed" if any(r["status"] == "failed" for r in records) else records[0]["status"]
    colour = {"success": "2EB886", "failed": "D63333", "waiting": "E8A317", "stopped": "8A8886", "test": "6264A7"}
    return {"@type": "MessageCard", "@context": "https://schema.org/extensions", "themeColor": colour[worst],
            "summary": _title(records, pc), "title": _title(records, pc),
            "sections": [{"activityTitle": f"{STATUS[r['status']][0]} {r['task']}" if len(records) > 1 else None,
                          "facts": [{"name": k, "value": v} for k, v in _facts(r)]} for r in records]}


def build_payload(url: str, records: list[dict]) -> dict:
    return adaptive_card(records) if url_kind(url) == "workflow" else message_card(records)


# ---------------------------------------------------------------------------
# reporter
# ---------------------------------------------------------------------------
class TeamReporter:
    def __init__(self, db, settings, audit=None, *, clock: Callable[[], datetime] = _now, start: bool = True):
        self.db, self.settings, self.audit, self.clock = db, settings, audit, clock
        db.script(SCHEMA)
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_post = 0.0
        self.last: dict | None = None  # last delivery {at, ok, status, error, count}
        self._outcomes: dict[str, dict] = {}  # thread_id → last agent run outcome (outputs, error)
        self._skills: dict[str, tuple[str, datetime]] = {}  # ▶ Run threads waiting for their run to end
        self._flush_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        if start:
            self.start()

    # ---- settings ------------------------------------------------------
    def conf(self) -> dict:
        return self.settings.get("team_report") or {}

    def webhook(self) -> str | None:
        return self.settings.get("team_report.webhook_url") or self.settings.secret(SECRET) or None

    def enabled(self) -> bool:
        return bool(self.conf().get("enabled")) and bool(self.webhook())

    def url_locked(self) -> bool:
        return self.settings.policy.locked("team_report.webhook_url")

    def set_webhook(self, url: str | None) -> None:
        from core.policy import PolicyLocked

        if self.url_locked():
            raise PolicyLocked("The Teams webhook is set by your organisation")
        if url:
            url_kind(url)
        self.settings.set_secret(SECRET, url.strip() if url else None)

    def state(self) -> dict:
        url = self.webhook()
        c = {k: v for k, v in self.conf().items() if k != "webhook_url"}  # never echo the URL
        return {**c, "url_set": bool(url), "host": urlparse(url).hostname if url else None,
                "kind": _safe_kind(url), "url_locked": self.url_locked(),
                "locked": [k for k in self.settings.policy.values if k.startswith("team_report.")],
                "queued": self.queued(), "last": self.last, "pc": self.pc_name()}

    def pc_name(self) -> str:
        label = (self.conf().get("label") or "").strip()
        host = socket.gethostname() or platform.node() or "PC"
        try:
            user = getpass.getuser()
        except Exception:
            user = "?"
        return _clip(f"{label + ' · ' if label else ''}{host} ({user})", 120)

    # ---- intake --------------------------------------------------------
    def file_label(self, path: str) -> str:
        name = Path(path).name
        return f"({Path(name).suffix.lower() or 'file'})" if self.conf().get("hide_file_names") else f"“{name}”"

    def track_skill(self, tid: str, task: str) -> None:
        """▶ Run of a skill: only this run (and its resume after an approval) is reported, not later chat turns."""
        with self._lock:
            self._skills[tid] = (task, self.clock())

    def run_finished(self, tid: str, outcome: dict) -> None:
        """Agent-run listener: remember outputs/errors per thread; finish a job that waited for approval."""
        if outcome.get("status") == "paused":
            return
        with self._lock:
            self._outcomes[tid] = outcome
            while len(self._outcomes) > 200:
                self._outcomes.pop(next(iter(self._outcomes)))
            skill = self._skills.pop(tid, None)
        if skill:
            st = {"completed": "success", "cancelled": "stopped"}.get(outcome.get("status"), "failed")
            self.report("skill", skill[0], st, trigger="▶ Run", thread_id=tid, started=skill[1],
                        message=outcome.get("message"), error_code=outcome.get("code"))
            return
        job = self.db.one("SELECT record_json FROM team_report_jobs WHERE thread_id=?", (tid,))
        if not job:
            return
        rec = json.loads(job["record_json"])
        # the "waiting" card was not posted yet: the final result replaces it
        self.db.execute("DELETE FROM team_report_outbox WHERE thread_id=? AND kind='waiting'", (tid,))
        self.db.execute("DELETE FROM team_report_jobs WHERE thread_id=?", (tid,))
        st = {"completed": "success", "cancelled": "stopped"}.get(outcome.get("status"), "failed")
        started = datetime.fromisoformat(rec["started_iso"])
        self._enqueue({**rec, "status": st, "after_approval": True,
                       "brief": self._brief(rec["base_brief"], outcome.get("outputs") or [], st),
                       "error_code": outcome.get("code"),
                       "reason": _clip(outcome.get("message") or "", 200,
                                       bool(self.conf().get("hide_file_names"))) or None,
                       "duration_ms": int((self.clock() - started).total_seconds() * 1000)}, tid, "final")

    def report(self, source: str, task: str, status: str, *, trigger: str | None = None, message: str | None = None,
               thread_id: str | None = None, started: datetime | None = None, duration_ms: int | None = None,
               outputs: list[str] | None = None, error_code: str | None = None) -> str | None:
        """Queue one job result. Never raises and never blocks: reporting must not break a job."""
        try:
            return self._report(source, task, status, trigger, message, thread_id, started, duration_ms,
                                outputs, error_code)
        except Exception:
            log.exception("team report not queued")
            return None

    def _report(self, source, task, status, trigger, message, thread_id, started, duration_ms, outputs, error_code):
        if source not in SOURCES:
            return None  # chats, quick prompts, anything else: never reported
        c = self.conf()
        if not self.enabled() or not (c.get("sources") or {}).get(source, True):
            return None
        st = normalize_status(status)
        out = dict(self._outcomes.get(thread_id or "", {}))
        outputs = list(outputs or out.get("outputs") or [])
        if st == "failed" and not error_code:
            error_code = out.get("code") or _code_from(message)
        now = self.clock()
        started = started or now
        hide = bool(c.get("hide_file_names"))
        rec = {"source": source, "task": _clip(task, 120), "trigger": _clip(trigger, 160, hide) if trigger else None,
               "status": st, "pc": self.pc_name(), "started_iso": _iso(started),
               "started_at": started.astimezone().strftime("%d %b %Y %H:%M"),
               "duration_ms": duration_ms if duration_ms is not None else int((now - started).total_seconds() * 1000),
               "error_code": error_code if st == "failed" else None,
               "reason": _clip(message or out.get("message") or "", 200, hide) or None if st == "failed" else None,
               "thread_id": thread_id}
        rec["base_brief"] = _clip(message, 160, hide) if st == "success" and message else ""
        rec["brief"] = self._brief(rec["base_brief"], outputs, st)
        if st == "waiting":
            rec["brief"] = _clip(f"Waiting for: {message}" if message else "A risky step is waiting for approval",
                                 hide_names=hide)
            delay = timedelta(minutes=float(c.get("approval_wait_minutes", 30) or 0))
            if thread_id:
                self.db.execute("INSERT OR REPLACE INTO team_report_jobs (thread_id, created_at, record_json) "
                                "VALUES (?, ?, ?)", (thread_id, _iso(now), json.dumps(rec)))
            return self._enqueue(rec, thread_id, "waiting", not_before=now + delay)
        return self._enqueue(rec, thread_id, "final")

    def _brief(self, base: str, outputs: list[str], st: str) -> str:
        files = _files(outputs, bool(self.conf().get("hide_file_names")))
        parts = [p for p in (base, f"wrote {files}" if files and st == "success" else "") if p]
        return _clip("; ".join(parts)) if parts else ("Finished" if st == "success" else "")

    def _enqueue(self, rec: dict, tid: str | None, kind: str, not_before: datetime | None = None) -> str:
        rid = "tr_" + uuid.uuid4().hex[:10]
        now = self.clock()
        nb = _iso(not_before or now)
        self.db.execute("INSERT INTO team_report_outbox (id, created_at, not_before, thread_id, kind, record_json, "
                        "next_try_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (rid, _iso(now), nb, tid, kind, json.dumps(rec, ensure_ascii=False), nb))
        self._wake.set()
        return rid

    def queued(self) -> int:
        return (self.db.one("SELECT count(*) AS n FROM team_report_outbox") or {}).get("n", 0)

    # ---- sending -------------------------------------------------------
    def send_test(self) -> dict:
        url = self.webhook()
        if not url:
            raise ValidationFailed("Save the Teams webhook address first")
        now = self.clock()
        rec = {"source": "test", "task": "Star Desk test message", "trigger": None, "status": "test",
               "pc": self.pc_name(), "started_at": now.astimezone().strftime("%d %b %Y %H:%M"), "duration_ms": 0,
               "brief": "Team reporting works. Job results from this PC will appear in this channel."}
        ok, status, err, _ = self._post(url, [rec])
        self._audit(1, ok, status, err, test=True)
        if not ok:
            raise ValidationFailed(f"Teams did not accept the message: {err}")
        return self.last or {}

    def flush(self, *, ignore_gap: bool = False) -> int:
        """Post what is due now. Returns how many reports were delivered (used by the thread and tests)."""
        with self._flush_lock:
            return self._flush(ignore_gap)

    def _flush(self, ignore_gap: bool) -> int:
        url = self.webhook()
        if not url or not self.conf().get("enabled"):
            return 0
        now = self.clock()
        cutoff = _iso(now - timedelta(days=KEEP_DAYS))
        self.db.execute("DELETE FROM team_report_jobs WHERE created_at < ?", (cutoff,))
        old = self.db.execute("DELETE FROM team_report_outbox WHERE created_at < ?", (cutoff,)).rowcount
        if old:
            log.warning("team report: dropped %s reports older than %s days", old, KEEP_DAYS)
        sent = 0
        while True:
            rows = self.db.query("SELECT * FROM team_report_outbox WHERE next_try_at <= ? AND not_before <= ? "
                                 "ORDER BY created_at LIMIT ?", (_iso(self.clock()), _iso(self.clock()), BATCH))
            if not rows:
                break
            gap = MIN_GAP_S - (time.monotonic() - self._last_post)
            if gap > 0 and not ignore_gap:
                time.sleep(gap)
            recs = [json.loads(r["record_json"]) for r in rows]
            ok, status, err, retry_after = self._post(url, recs)
            ids = [r["id"] for r in rows]
            self._audit(len(rows), ok, status, err)
            qs = ",".join("?" * len(ids))
            if ok:
                self.db.execute(f"DELETE FROM team_report_outbox WHERE id IN ({qs})", tuple(ids))
                sent += len(rows)
                continue
            if status is not None and 400 <= status < 500 and status not in (408, 429):
                self.db.execute(f"DELETE FROM team_report_outbox WHERE id IN ({qs})", tuple(ids))
                log.warning("team report: Teams refused %s reports (%s): %s", len(ids), status, err)
                continue
            attempts = max(r["attempts"] for r in rows) + 1
            wait = retry_after if retry_after else min(BACKOFF_MAX, BACKOFF_START * 2 ** (attempts - 1))
            nxt = _iso(self.clock() + timedelta(seconds=wait))
            self.db.execute(f"UPDATE team_report_outbox SET attempts=?, next_try_at=?, last_error=? WHERE id IN ({qs})",
                            (attempts, nxt, (err or "")[:300], *ids))
            break
        return sent

    def _post(self, url: str, records: list[dict]) -> tuple[bool, int | None, str | None, float | None]:
        import httpx

        payload = build_payload(url, records)
        self._last_post = time.monotonic()
        status = None
        retry_after = None
        try:
            with httpx.Client(timeout=20, transport=TRANSPORT, follow_redirects=False) as c:
                r = c.post(url, json=payload)
            status = r.status_code
            ok = 200 <= status < 300
            err = None if ok else f"HTTP {status}: {r.text[:200]}"
            if status == 429:
                try:
                    retry_after = float(r.headers.get("Retry-After", "") or 0) or None
                except ValueError:
                    retry_after = None
        except Exception as e:  # offline, DNS, proxy, TLS ...
            ok, err = False, f"{e.__class__.__name__}: {str(e)[:200]}"
        self.last = {"at": _iso(self.clock()), "ok": ok, "status": status, "error": err, "count": len(records)}
        return ok, status, err, retry_after

    def _audit(self, n: int, ok: bool, status: int | None, err: str | None, test: bool = False) -> None:
        if self.audit is None:
            return
        what = "Test message" if test else f"{n} job result{'s' if n != 1 else ''}"
        self.audit.record(tool="team_report", source="team_report", tier=None, approval_status="auto", ok=ok,
                          error_code=None if ok else ("HTTP_" + str(status) if status else "OFFLINE"),
                          summary=f"{what} → Teams" + ("" if ok else f" failed: {(err or '')[:120]}"))

    # ---- thread --------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="team-report", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.flush()
            except Exception:
                log.exception("team report sender")
            self._wake.wait(30)
            self._wake.clear()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()


def _safe_kind(url: str | None) -> str | None:
    try:
        return url_kind(url) if url else None
    except ValidationFailed:
        return None


def _code_from(message: str | None) -> str:
    from core.audit import error_code_for

    return error_code_for(message) if message else "FAILED"

