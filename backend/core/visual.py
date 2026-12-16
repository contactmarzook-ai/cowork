"""Visual (front-end) automation: shared state for the web and desktop runners (SPEC §42).

Visual Flows click and type in a visible browser (Playwright) or in desktop apps (pywinauto + PyAutoGUI). They are
started by a text or voice prompt, find their targets by DOM selector or the Windows accessibility tree (never by
screen pixels), and once a run works it is saved as a Flow that replays with no model at all.

This module holds what both runners share:

* **Sessions**: one per chat (``thread:<id>``) or flow run (``flow:<run_id>``). ``active`` while that run controls
  the screen; the Electron shell shows the "Star Desk is controlling the mouse" badge and listens for double-Esc
  while any session is active.
* **Abort**: :func:`abort_all` (double-Esc, the PyAutoGUI corner fail-safe, or Stop) marks every session aborted,
  calls the hooks the app registered (cancel that chat run / flow run) and the runners' kill hooks (close the
  browser). Every action checks :func:`check` first, so nothing more happens after an abort.
* **Risk**: clicks on Submit / File / Pay / Delete / Send are Tier 3, so the approval card appears first.
* **Options**: slow motion, highlight-only dry run, from settings and the run.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

WEB_GROUP = "visual_web"
DESKTOP_GROUP = "visual_desktop"
GROUPS = (WEB_GROUP, DESKTOP_GROUP)
DEFAULT_SLOW_MO = 250
BADGE_TEXT = "Star Desk is controlling the mouse — press Esc twice to stop."
BANNER_TEXT = ("Visual mode controls your mouse and browser on screen. On 8 GB local PCs it runs slower than "
               "Background Flows and may pause on unexpected popups. Best used for repeatable tasks saved as a Flow. "
               "Press Esc twice anytime to stop.")

# Clicks that commit something outside the PC: always Tier 3 (approval card first). Whole words, any case.
HIGH_RISK = re.compile(
    r"\b(submit|file|filing|pay|payment|delete|remove|send|transfer|confirm\s+payment|place\s+order|purchase)\b",
    re.IGNORECASE)
# a desktop menu-bar "File" opens a menu; it does not file anything
MENU_TYPES = {"menuitem", "menu", "menubar"}


class VisualAborted(Exception):
    """Raised by :func:`check` once the user stopped visual control."""


@dataclass
class Options:
    slow_mo: int = DEFAULT_SLOW_MO  # ms between browser actions (Playwright slow_mo) and glide speed
    highlight_only: bool = False  # dry run: outline targets, never click or type
    highlight_ms: int = 600  # how long a target glows before the click


@dataclass
class Session:
    key: str  # "thread:<id>" | "flow:<run_id>"
    active: bool = False
    aborted: bool = False
    kinds: set = field(default_factory=set)  # {"web", "desktop"}
    last: float = 0.0
    actions: int = 0
    data: dict = field(default_factory=dict)  # runner-owned (e.g. the browser page id)


_lock = threading.RLock()
_sessions: dict[str, Session] = {}
_hooks: dict[str, Callable[[str], Any]] = {}  # session prefix -> cancel(id)
_killers: list[Callable[[], None]] = []  # runner kill hooks (close browsers)
_last_abort: dict = {}


def session_key(ctx: Any) -> str:
    """The session for a tool call: its flow run, else its chat, else one shared session."""
    rid = getattr(ctx, "run_id", None) or ""
    if rid.startswith("flow_"):
        return f"flow:{rid}"
    tid = getattr(ctx, "thread_id", None)
    return f"thread:{tid}" if tid else "thread:-"


def get(key: str) -> Session:
    with _lock:
        s = _sessions.get(key)
        if s is None or s.aborted:
            s = _sessions[key] = Session(key)
        return s


def begin(key: str, kind: str) -> Session:
    """Mark a session as controlling the screen (called by every visual action)."""
    with _lock:
        s = _sessions.get(key)
        if s is not None and s.aborted:
            raise VisualAborted("Visual control was stopped (Esc pressed twice). Nothing more was clicked.")
        s = s or get(key)
        s.active = True
        s.kinds.add(kind)
        s.last = time.time()
        s.actions += 1
        return s


def release(key: str) -> None:
    """The run that owned this session finished: the badge goes away, the browser page stays for the user."""
    with _lock:
        s = _sessions.get(key)
        if s is not None:
            s.active = False
            if s.aborted:
                _sessions.pop(key, None)


def check(key: str) -> None:
    with _lock:
        s = _sessions.get(key)
        aborted = s is not None and s.aborted
    if aborted:
        raise VisualAborted("Visual control was stopped (Esc pressed twice). Nothing more was clicked.")


def is_aborted(key: str) -> bool:
    with _lock:
        s = _sessions.get(key)
        return bool(s and s.aborted)


def register_hook(prefix: str, fn: Callable[[str], Any]) -> None:
    """``fn(id)`` cancels the run behind sessions ``<prefix>:<id>`` (the app registers chat and flow cancel)."""
    _hooks[prefix] = fn


def register_killer(fn: Callable[[], None]) -> None:
    if fn not in _killers:
        _killers.append(fn)


def abort_all(reason: str = "Esc pressed twice") -> dict:
    """Stop all visual control at once: mark sessions, cancel their runs, close the visual browser."""
    with _lock:
        hit = [s for s in _sessions.values() if s.active or s.actions]
        for s in _sessions.values():
            s.aborted = True
            s.active = False
        keys = [s.key for s in hit]
    cancelled = []
    for key in keys:
        prefix, _, ident = key.partition(":")
        fn = _hooks.get(prefix)
        if fn and ident and ident != "-":
            try:
                if fn(ident):
                    cancelled.append(key)
            except Exception:
                pass
    for kill in list(_killers):
        try:
            kill()
        except Exception:
            pass
    _last_abort.clear()
    _last_abort.update({"at": time.time(), "reason": reason, "sessions": keys, "cancelled": cancelled})
    return {"stopped": len(keys), "sessions": keys, "cancelled": cancelled, "reason": reason}


def state() -> dict:
    """For the Electron shell: show the badge and arm double-Esc while ``active``."""
    with _lock:
        active = [s for s in _sessions.values() if s.active and not s.aborted]
        return {"active": bool(active), "sessions": [{"key": s.key, "kinds": sorted(s.kinds)} for s in active],
                "badge": BADGE_TEXT, "last_abort": dict(_last_abort) or None}


def reset() -> None:
    """Tests: forget every session."""
    with _lock:
        _sessions.clear()
        _last_abort.clear()


# ---------------------------------------------------------------------------
# risk and options
# ---------------------------------------------------------------------------
def high_risk(*labels: Any, control_type: str | None = None) -> bool:
    """True when a click target looks like it commits something (Submit, File, Pay, Delete, Send…)."""
    parts = [str(x).strip() for x in labels if x]
    if control_type and control_type.replace(" ", "").lower() in MENU_TYPES:
        parts = [x for x in parts if x.lower() != "file"]
    text = " ".join(parts)
    if not text:
        return False
    # selectors like #pay-now or [name=submitBtn]: split words on punctuation and camelCase
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    text = re.sub(r"[_\-#.\[\]=\"'()>:]+", " ", text)
    return bool(HIGH_RISK.search(text))


def options(ctx: Any) -> Options:
    """Run options: the flow run's choice (``extras['visual']``), else settings."""
    given = (getattr(ctx, "extras", None) or {}).get("visual") or {}
    settings = getattr(ctx, "settings", None)
    slow = given.get("slow_mo")
    if slow is None and settings is not None:
        slow = settings.get("visual.slow_mo", DEFAULT_SLOW_MO)
    try:
        slow = max(0, min(2000, int(slow if slow is not None else DEFAULT_SLOW_MO)))
    except (TypeError, ValueError):
        slow = DEFAULT_SLOW_MO
    return Options(slow_mo=slow, highlight_only=bool(given.get("highlight_only")))
