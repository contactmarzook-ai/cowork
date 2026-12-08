"""Local scheduler (SPEC §20.1): run skills on a timetable while Star Desk is open.

No external cron: an asyncio task inside the FastAPI process wakes every few seconds, finds due
schedules and runs each one on its own chat thread in a worker thread. Tier 1/2 actions run
automatically; a Tier 3 action pauses the run for the user's approval and raises a notification.
"""
from __future__ import annotations

import asyncio
import calendar
import json
import logging
import re
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable

from core.errors import NotFound, ValidationFailed

log = logging.getLogger(__name__)

TICK_SECONDS = 20
PRESETS = ["Every weekday at 09:00", "Every Friday at 17:00", "Daily at 18:00", "Monthly on the 1st at 09:00"]
_DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
_DAY_NAMES = {"sunday": 0, "monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4, "friday": 5, "saturday": 6,
              **{d: i for i, d in enumerate(_DAYS)}}
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_FIELDS = [("minute", 0, 59), ("hour", 0, 23), ("day of month", 1, 31), ("month", 1, 12), ("day of week", 0, 7)]
_HELP = ("Use e.g. 'Every weekday at 09:00', 'Every Friday at 17:00', 'Daily at 18:00', "
         "'Monthly on the 1st at 09:00', 'Every hour', or a 5-field cron like '30 8 * * 1-5'")


def now_local() -> datetime:
    return datetime.now().astimezone().replace(second=0, microsecond=0)


# ---------------------------------------------------------------------------
# cron
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Cron:
    expr: str
    minutes: frozenset[int]
    hours: frozenset[int]
    dom: frozenset[int]
    months: frozenset[int]
    dow: frozenset[int]
    dom_any: bool
    dow_any: bool

    def _day_ok(self, d: datetime) -> bool:
        if d.month not in self.months:
            return False
        dom_ok = d.day in self.dom
        dow_ok = (d.isoweekday() % 7) in self.dow
        if self.dom_any and self.dow_any:
            return True
        if self.dom_any:
            return dow_ok
        if self.dow_any:
            return dom_ok
        return dom_ok or dow_ok  # both restricted: standard cron ORs them

    def next_after(self, after: datetime) -> datetime:
        """First matching minute strictly after ``after`` (an aware datetime, local time)."""
        start = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        day = start.replace(hour=0, minute=0)
        hours, minutes = sorted(self.hours), sorted(self.minutes)
        # PC-local input: re-resolve the offset per date (DST). Any other fixed offset is kept as is.
        system_local = after.utcoffset() == after.replace(tzinfo=None).astimezone().utcoffset()
        for _ in range(366 * 5):
            if self._day_ok(day):
                for h in hours:
                    for m in minutes:
                        cand = day.replace(hour=h, minute=m)
                        if cand >= start:
                            return cand.replace(tzinfo=None).astimezone() if system_local else cand
            day = (day + timedelta(days=1)).replace(hour=0, minute=0)
        raise ValidationFailed(f"'{self.expr}' never runs")


def _field(text: str, idx: int) -> tuple[frozenset[int], bool]:
    name, lo, hi = _FIELDS[idx]
    names = _MONTHS if idx == 3 else _DAYS if idx == 4 else None
    out: set[int] = set()

    def num(tok: str) -> int:
        t = tok.lower()
        if names and t[:3] in names and not t.isdigit():
            return names.index(t[:3]) + (1 if idx == 3 else 0)
        if not t.isdigit():
            raise ValidationFailed(f"Bad {name} '{tok}'. {_HELP}")
        v = int(t)
        if not lo <= v <= hi:
            raise ValidationFailed(f"{name} {v} is out of range {lo}-{hi}")
        return v

    for part in text.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                raise ValidationFailed(f"Bad step '/{s}' in {name}")
            step = int(s)
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1)
            a, b = num(x), num(y)
            if a > b:
                raise ValidationFailed(f"Bad range '{part}' in {name}")
        else:
            a = b = num(part)
            if step > 1:
                b = hi
        out.update(range(a, b + 1, step))
    if idx == 4 and 7 in out:
        out.discard(7)
        out.add(0)
    return frozenset(out), text.strip() == "*"


def parse_cron(expr: str) -> Cron:
    parts = expr.split()
    if len(parts) != 5:
        raise ValidationFailed(f"'{expr}' is not a valid schedule. {_HELP}")
    f = [_field(p, i) for i, p in enumerate(parts)]
    return Cron(" ".join(parts), f[0][0], f[1][0], f[2][0], f[3][0], f[4][0], f[2][1], f[4][1])


_TIME = r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?"


def _hm(h: str, m: str | None, ampm: str | None) -> tuple[int, int]:
    hour, minute = int(h), int(m or 0)
    if ampm:
        if not 1 <= hour <= 12:
            raise ValidationFailed(f"Bad time {h}{ampm}")
        hour = hour % 12 + (12 if ampm == "pm" else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValidationFailed(f"Bad time {h}:{m or '00'}")
    return hour, minute


def parse_when(text: str) -> Cron:
    """Plain-English presets or a 5-field cron expression → :class:`Cron`."""
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not t:
        raise ValidationFailed(f"When should it run? {_HELP}")
    if t in ("every hour", "hourly"):
        return parse_cron("0 * * * *")
    m = re.fullmatch(rf"every weekday(?:s)? at {_TIME}", t)
    if m:
        h, mi = _hm(*m.groups())
        return parse_cron(f"{mi} {h} * * 1-5")
    m = re.fullmatch(rf"(?:daily|every day) at {_TIME}", t)
    if m:
        h, mi = _hm(*m.groups())
        return parse_cron(f"{mi} {h} * * *")
    m = re.fullmatch(rf"every ([a-z]+?)s? at {_TIME}", t)
    if m and m.group(1) in _DAY_NAMES:
        h, mi = _hm(*m.groups()[1:])
        return parse_cron(f"{mi} {h} * * {_DAY_NAMES[m.group(1)]}")
    m = re.fullmatch(rf"monthly on the (\d{{1,2}})(?:st|nd|rd|th)? at {_TIME}", t)
    if m:
        d = int(m.group(1))
        if not 1 <= d <= 31:
            raise ValidationFailed(f"Day {d} is not a day of the month")
        h, mi = _hm(*m.groups()[1:])
        return parse_cron(f"{mi} {h} {d} * *")
    if re.fullmatch(r"[\d*,/\-a-z]+( [\d*,/\-a-z]+){4}", t):
        return parse_cron(t)
    raise ValidationFailed(f"'{text}' is not a schedule Star Desk understands. {_HELP}")


def describe(cron: Cron) -> str:
    """Short human text for a cron (used in the list)."""
    mins, hrs = sorted(cron.minutes), sorted(cron.hours)
    at = f"{hrs[0]:02d}:{mins[0]:02d}" if len(mins) == 1 and len(hrs) == 1 else None
    if at and cron.dom_any and cron.months == frozenset(range(1, 13)):
        if cron.dow_any:
            return f"Daily at {at}"
        if cron.dow == frozenset(range(1, 6)):
            return f"Every weekday at {at}"
        if len(cron.dow) == 1:
            return f"Every {calendar.day_name[(next(iter(cron.dow)) - 1) % 7]} at {at}"
    if at and cron.dow_any and len(cron.dom) == 1 and cron.months == frozenset(range(1, 13)):
        d = next(iter(cron.dom))
        suf = "th" if 10 <= d % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(d % 10, "th")
        return f"Monthly on the {d}{suf} at {at}"
    if cron.expr == "0 * * * *":
        return "Every hour"
    return f"cron: {cron.expr}"


# ---------------------------------------------------------------------------
# store + runner
# ---------------------------------------------------------------------------
def parse_sse(chunk: str) -> list[tuple[str, dict]]:
    out = []
    for block in chunk.split("\n\n"):
        ev, data = None, None
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                try:
                    data = json.loads(line[5:].strip())
                except ValueError:
                    data = {}
        if ev:
            out.append((ev, data or {}))
    return out


class Scheduler:
    """CRUD + timing. ``run_fn(schedule) -> (thread_id, status, message)`` does the actual run (wired by the app)."""

    def __init__(self, db, settings, run_fn: Callable[[dict], tuple[str | None, str, str]],
                 notify=None, clock: Callable[[], datetime] = now_local,
                 validate: Callable[[dict], None] | None = None):
        self.db, self.settings, self.run_fn, self.notify, self.clock = db, settings, run_fn, notify, clock
        self.validate = validate or (lambda s: None)
        self.running: set[str] = set()
        self._lock = threading.Lock()
        self._task: asyncio.Task | None = None

    # ---- state ----------------------------------------------------------
    @property
    def paused(self) -> bool:
        return bool(self.settings.get("scheduler.paused", False))

    def set_paused(self, paused: bool) -> None:
        self.settings.update({"scheduler": {"paused": bool(paused)}})

    # ---- CRUD -----------------------------------------------------------
    def _row(self, sid: str) -> dict:
        r = self.db.one("SELECT * FROM schedules WHERE id=?", (sid,))
        if not r:
            raise NotFound(f"Schedule {sid} not found")
        return r

    def public(self, r: dict) -> dict:
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        try:
            d["inputs"] = json.loads(d.pop("inputs_json") or "{}")
        except ValueError:
            d["inputs"] = {}
        try:
            d["description"] = describe(parse_when(d["cron_or_preset"]))
        except ValidationFailed as e:
            d["description"] = f"invalid: {e.message}"
        d["running"] = d["id"] in self.running
        return d

    def list(self) -> list[dict]:
        return [self.public(r) for r in self.db.query("SELECT * FROM schedules ORDER BY created_at")]

    def get(self, sid: str) -> dict:
        return self.public(self._row(sid))

    def has_enabled(self) -> bool:
        return bool(self.db.one("SELECT 1 AS x FROM schedules WHERE enabled=1"))

    def create(self, body: dict) -> dict:
        name = str(body.get("name") or "").strip()[:120]
        if not name:
            raise ValidationFailed("Give the schedule a name")
        when = str(body.get("cron_or_preset") or "").strip()
        cron = parse_when(when)
        rec = {"id": "sch_" + uuid.uuid4().hex[:10], "name": name, "skill_id": str(body.get("skill_id") or ""),
               "workspace_id": body.get("workspace_id") or None, "inputs": dict(body.get("inputs") or {}),
               "cron_or_preset": when, "enabled": bool(body.get("enabled", True))}
        self.validate(rec)
        now = self.clock()
        self.db.execute(
            "INSERT INTO schedules(id,name,skill_id,workspace_id,inputs_json,cron_or_preset,enabled,next_run_at,"
            "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (rec["id"], name, rec["skill_id"], rec["workspace_id"], json.dumps(rec["inputs"]), when,
             int(rec["enabled"]), cron.next_after(now).isoformat(), now.isoformat()))
        return self.get(rec["id"])

    def update(self, sid: str, body: dict) -> dict:
        cur = self.public(self._row(sid))
        rec = {**cur, **{k: v for k, v in body.items() if k in
                         ("name", "skill_id", "workspace_id", "inputs", "cron_or_preset", "enabled")}}
        rec["name"] = str(rec["name"] or "").strip()[:120]
        if not rec["name"]:
            raise ValidationFailed("Give the schedule a name")
        cron = parse_when(rec["cron_or_preset"])
        self.validate(rec)
        nxt = cron.next_after(self.clock()).isoformat()
        self.db.execute(
            "UPDATE schedules SET name=?,skill_id=?,workspace_id=?,inputs_json=?,cron_or_preset=?,enabled=?,"
            "next_run_at=? WHERE id=?",
            (rec["name"], rec["skill_id"], rec["workspace_id"] or None, json.dumps(rec["inputs"] or {}),
             rec["cron_or_preset"], int(bool(rec["enabled"])), nxt, sid))
        return self.get(sid)

    def delete(self, sid: str) -> None:
        self._row(sid)
        self.db.execute("DELETE FROM schedules WHERE id=?", (sid,))

    # ---- timing ---------------------------------------------------------
    def mark_missed(self) -> int:
        """Startup: runs whose time passed while Star Desk was closed are skipped (not run late)."""
        now = self.clock()
        n = 0
        for r in self.db.query("SELECT * FROM schedules WHERE enabled=1 AND next_run_at IS NOT NULL"):
            if datetime.fromisoformat(r["next_run_at"]) < now - timedelta(minutes=2):
                try:
                    nxt = parse_when(r["cron_or_preset"]).next_after(now).isoformat()
                except ValidationFailed:
                    nxt = None
                self.db.execute("UPDATE schedules SET last_status=?, next_run_at=? WHERE id=?",
                                ("missed", nxt, r["id"]))
                n += 1
        return n

    def due(self) -> list[dict]:
        if self.paused:
            return []
        now = self.clock()
        out = []
        for r in self.db.query("SELECT * FROM schedules WHERE enabled=1 AND next_run_at IS NOT NULL"):
            if r["id"] not in self.running and datetime.fromisoformat(r["next_run_at"]) <= now:
                out.append(r)
        return out

    def run(self, sid: str) -> dict:
        """Run one schedule now (blocking). Returns ``{thread_id, status}``."""
        r = self._row(sid)
        with self._lock:
            if sid in self.running:
                raise ValidationFailed("This schedule is already running")
            self.running.add(sid)
        now = self.clock()
        try:
            nxt = parse_when(r["cron_or_preset"]).next_after(now).isoformat()
        except ValidationFailed:
            nxt = None
        self.db.execute("UPDATE schedules SET last_run_at=?, next_run_at=?, last_status='running' WHERE id=?",
                        (now.isoformat(), nxt, sid))
        try:
            tid, status, message = self.run_fn(self.public(r))
        except Exception as e:  # never let one schedule kill the loop
            log.exception("schedule %s failed", sid)
            tid, status, message = None, "failed", str(getattr(e, "message", e))
        finally:
            with self._lock:
                self.running.discard(sid)
        label = status if status != "failed" else f"failed: {message}"[:300]
        self.db.execute("UPDATE schedules SET last_status=?, last_thread_id=? WHERE id=?", (label, tid, sid))
        if self.notify:
            if status == "needs_approval":
                self.notify.publish("approval", f"⏰ {r['name']} needs your approval", message, tid, schedule_id=sid)
            elif status == "failed":
                self.notify.publish("failed", f"⏰ {r['name']} failed", message, tid, schedule_id=sid)
        return {"thread_id": tid, "status": status, "message": message}

    def run_in_background(self, sid: str) -> None:
        self._row(sid)
        if sid in self.running:
            raise ValidationFailed("This schedule is already running")
        threading.Thread(target=self._safe_run, args=(sid,), name=f"schedule-{sid}", daemon=True).start()

    def _safe_run(self, sid: str) -> None:
        try:
            self.run(sid)
        except Exception:
            log.exception("schedule %s", sid)

    def tick(self) -> list[str]:
        started = []
        for r in self.due():
            self.run_in_background(r["id"])
            started.append(r["id"])
        return started

    # ---- asyncio loop ---------------------------------------------------
    async def _loop(self, interval: float) -> None:
        while True:
            try:
                self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(interval)

    def start(self, interval: float = TICK_SECONDS) -> None:
        self.mark_missed()
        self._task = asyncio.get_event_loop().create_task(self._loop(interval))

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass


def run_skill_schedule(agent, skills, settings, schedule: dict[str, Any]) -> tuple[str | None, str, str]:
    """Execute a schedule: render its skill and run it on a new thread with Tier 2 auto-approved."""
    from core.skills import render, render_steps

    sk = skills.skill(schedule["skill_id"])
    message = render(sk, schedule.get("inputs") or {})
    ws_id = schedule.get("workspace_id")
    if ws_id:
        ws = next((w for w in settings.workspaces() if w["id"] == ws_id), None)
        if not ws:
            raise ValidationFailed("The schedule's workspace is no longer approved")
        message += f"\n\nWork in: {ws['path']}"
    title = f"⏰ {schedule['name']}"
    tid = agent.create_thread(title)["thread_id"]
    status, msg = "ok", ""
    for chunk in agent.stream_chat(tid, message, display=title, auto_tier2=True, source="schedule",
                                   checklist=render_steps(sk, schedule.get("inputs") or {})):
        for ev, data in parse_sse(chunk):
            if ev == "approval.required":
                acts = data.get("actions") or []
                status = "needs_approval"
                msg = "; ".join(a.get("title", "") for a in acts)[:300] or "A risky step is waiting for you"
            elif ev == "error":
                status, msg = "failed", data.get("message") or "error"
    return tid, status, msg
