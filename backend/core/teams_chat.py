"""Chat with Star Desk from Microsoft Teams (SPEC §38.4).

Star Desk polls one chosen Teams chat through Microsoft Graph with the user's own Microsoft 365 sign-in, so nothing is
installed in Teams and no port is opened. Only the signed-in user's own messages run; Star Desk's own posts start
with "⭐" and are skipped. Each request continues one Star Desk chat ("💬 Teams"); risky steps and plan reviews can be
answered by replying "approve" / "reject" (unless switched off). Works with the local or the online model.
"""
from __future__ import annotations

import html
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.errors import Conflict, ValidationFailed

log = logging.getLogger(__name__)

GRAPH = "https://graph.microsoft.com/v1.0"
MARK = "⭐"
SCHEMA = """
CREATE TABLE IF NOT EXISTS teams_chat_state (key TEXT PRIMARY KEY, value TEXT);
"""
HELP = (f"{MARK} Star Desk — send a request in plain words, e.g. \"summarise the Q3 tracker\".<br>"
        "Commands: <b>status</b>, <b>new</b> (start a fresh conversation), <b>stop</b>, "
        "<b>approve</b> / <b>reject</b> (answer a waiting step), <b>help</b>.<br>"
        "Start a request with <b>web:</b> to let it search and read web sites, <b>deep:</b> for a detailed answer "
        "or <b>short:</b> for a concise one, e.g. <i>web deep: latest SEBI circulars on mutual funds</i>.")
APPROVE = {"approve", "approved", "yes", "y", "ok", "okay", "go", "go ahead", "run", "run it", "proceed"}
REJECT = {"reject", "rejected", "no", "n", "cancel", "don't", "dont", "deny"}
COMMANDS = {"help", "status", "new", "stop"}


_OPT_RE = re.compile(r"^\s*((?:(?:web|deep|short)[\s,+]*)+):\s*", re.I)


def request_options(text: str) -> tuple[str, bool, str | None]:
    """'web deep: question' → (question, web on, "deep"). Web is off unless asked (SPEC §39.3)."""
    m = _OPT_RE.match(text or "")
    if not m:
        return text, False, None
    words = set(re.findall(r"web|deep|short", m.group(1).lower()))
    style = "deep" if "deep" in words else "short" if "short" in words else None
    rest = text[m.end():].strip()
    return (rest or text), "web" in words, style


def strip_html(s: str) -> str:
    s = re.sub(r"<(br|/p|/div|/li)\s*/?>", "\n", s or "", flags=re.I)
    s = re.sub(r"<at[^>]*>.*?</at>", "", s, flags=re.I | re.S)  # @mentions
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"[ \t]+", " ", html.unescape(s)).strip()


def parse_command(text: str, prefix: str = "") -> tuple[str, str] | None:
    """(kind, text) for one message — kind: help | status | new | stop | approve | reject | ask; None = not for us."""
    t = (text or "").strip()
    if prefix:
        low = t.lower()
        for p in (prefix, "@" + prefix):
            if low == p or low.startswith(p + " ") or low.startswith(p + ",") or low.startswith(p + ":"):
                t = t[len(p):].lstrip(" ,:")
                break
        else:
            return None
    if not t:
        return ("help", "")
    word = re.sub(r"[.!]+$", "", t.lower()).strip()
    if word in COMMANDS:
        return (word, "")
    if word in APPROVE:
        return ("approve", "")
    if word in REJECT:
        return ("reject", "")
    return ("ask", t)


def to_html(text: str) -> str:
    """Plain/Markdown-ish answer → safe Teams HTML (escaped; bold and line breaks kept)."""
    esc = html.escape(text or "")
    esc = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc)
    return esc.replace("\n", "<br>")


class TeamsChat:
    """Polling loop + command handling. ``agent`` is the AgentService."""

    def __init__(self, db: Any, settings: Any, agent: Any, audit: Any, start: bool = False):
        self.db, self.settings, self.agent, self.audit = db, settings, agent, audit
        db.script(SCHEMA)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._posted: list[str] = []  # ids of our own posts (never run as requests)
        self._me: str | None = None
        self.last_poll: str | None = None
        self.last_error: str | None = None
        self.running_tid: str | None = None
        self.waiting: dict | None = None  # {kind: approval|plan, id, tid, text}
        self._opts: dict = {}  # web / answer_style of the running request (SPEC §39.3)
        self.sync = False  # tests: run requests in the polling thread
        self._runner: threading.Thread | None = None
        if start:
            self.start()

    # ---- state ---------------------------------------------------------
    def conf(self) -> dict:
        return self.settings.get("teams_chat") or {}

    def _kv(self, key: str, value: str | None = None) -> str | None:
        if value is None:
            row = self.db.one("SELECT value FROM teams_chat_state WHERE key=?", (key,))
            return row["value"] if row else None
        self.db.execute("INSERT INTO teams_chat_state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET "
                        "value=excluded.value", (key, value))
        return value

    def problem(self) -> str | None:
        """Why it cannot run right now (None = ready)."""
        from core import oauth

        c = self.conf()
        if not c.get("enabled"):
            return "Teams chat is off"
        if not self.settings.get("connectors.m365.client_id"):
            return "IT must register the Microsoft 365 app first (client ID in Settings → Connected)"
        if not oauth.signed_in(self.settings, "m365"):
            return "Sign in to Microsoft 365 (Settings → Connected)"
        scope = oauth.granted_scope(self.settings, "m365")
        if scope and "chat.readwrite" not in scope.lower():
            return "Sign in again to allow Teams chat (the earlier sign-in did not include chats)"
        if not c.get("chat_id"):
            return "Choose the Teams chat to use"
        return None

    def state(self) -> dict:
        from core import oauth

        c = self.conf()
        scope = oauth.granted_scope(self.settings, "m365")
        return {"enabled": bool(c.get("enabled")), "ready": self.problem() is None, "problem": self.problem(),
                "signed_in": oauth.signed_in(self.settings, "m365"),
                "scope_ok": (not scope) or "chat.readwrite" in scope.lower(),
                "chat_id": c.get("chat_id") or "", "chat_label": c.get("chat_label") or "",
                "last_poll": self.last_poll, "last_error": self.last_error,
                "thread_id": self._kv("thread_id"), "running": self.running_tid is not None,
                "waiting": (self.waiting or {}).get("text")}

    # ---- Graph ---------------------------------------------------------
    def _graph(self, method: str, path: str, **kw: Any) -> dict:
        from core import oauth

        token = oauth.access_token(self.settings, "m365")
        with oauth.client() as c:
            r = c.request(method, GRAPH + path, headers={"Authorization": f"Bearer {token}"}, **kw)
        if r.status_code == 403:
            raise Conflict("Microsoft 365 refused access to the chat (403). Sign in again to allow Teams chat.")
        if r.status_code >= 400:
            raise Conflict(f"Teams request failed (HTTP {r.status_code})")
        try:
            return r.json() if r.content else {}
        except ValueError:
            return {}

    def me(self) -> str:
        if not self._me:
            self._me = self._graph("GET", "/me?$select=id,displayName").get("id")
        return self._me or ""

    def chats(self) -> list[dict]:
        out = []
        data = self._graph("GET", "/me/chats?$top=50&$expand=members")
        me = self.me()
        for ch in data.get("value") or []:
            label = ch.get("topic")
            if not label:
                names = [m.get("displayName") for m in ch.get("members") or [] if m.get("userId") != me]
                label = ("Chat with " + ", ".join(n for n in names if n)) if any(names) else "Chat with yourself"
            out.append({"id": ch.get("id"), "label": label, "type": ch.get("chatType") or "chat"})
        return out

    def post(self, text_html: str) -> str | None:
        chat = self.conf().get("chat_id")
        if not chat:
            raise ValidationFailed("Choose the Teams chat first")
        body = text_html if text_html.startswith(MARK) else f"{MARK} {text_html}"
        res = self._graph("POST", f"/chats/{chat}/messages", json={"body": {"contentType": "html", "content": body}})
        mid = res.get("id")
        if mid:
            self._posted = (self._posted + [mid])[-200:]
        return mid

    # ---- one poll ------------------------------------------------------
    def poll_once(self) -> int:
        """Read new messages and handle them. Returns how many requests/commands were handled."""
        if self.problem() is not None:
            return 0
        chat = self.conf()["chat_id"]
        since = self._kv("since:" + chat)
        if since is None:  # first time: only what arrives from now on
            since = self._kv("since:" + chat, _now())
        data = self._graph("GET", f"/chats/{chat}/messages?$top=20&$orderby=createdDateTime desc")
        self.last_poll = _now()
        msgs = [m for m in data.get("value") or [] if (m.get("createdDateTime") or "") > since]
        msgs.sort(key=lambda m: m.get("createdDateTime") or "")
        me = self.me()
        handled = 0
        for m in msgs:
            since = max(since, m.get("createdDateTime") or since)
            self._kv("since:" + chat, since)
            if m.get("messageType") not in (None, "message") or m.get("id") in self._posted:
                continue
            sender = ((m.get("from") or {}).get("user") or {}).get("id")
            text = strip_html((m.get("body") or {}).get("content") or "")
            if sender != me or not text or text.startswith(MARK):
                continue
            cmd = parse_command(text, self.conf().get("prefix") or "")
            if cmd is None:
                continue
            handled += 1
            self.audit.record(tool="teams_chat", source="teams_chat", tier=None, approval_status="auto", ok=True,
                              summary=f"Teams message: {cmd[0]}" + (f" — {cmd[1][:80]}" if cmd[1] else ""))
            self.handle(*cmd)
        return handled

    # ---- commands ------------------------------------------------------
    def handle(self, kind: str, text: str) -> None:
        if kind == "help":
            self.post(HELP)
        elif kind == "status":
            tid = self._kv("thread_id")
            if self.running_tid:
                self.post("Working on your last request.")
            elif self.waiting:
                self.post(f"Waiting for you: {html.escape(self.waiting['text'])}. Reply <b>approve</b> or <b>reject</b>.")
            else:
                self.post("Ready." + (" Continuing the current conversation — send <b>new</b> to start fresh."
                                      if tid else ""))
        elif kind == "new":
            self._kv("thread_id", "")
            self.waiting = None
            self.post("Started a new conversation.")
        elif kind == "stop":
            if self.running_tid and self.agent.cancel(self.running_tid):
                self.post("Stopping…")
            else:
                self.post("Nothing is running.")
        elif kind in ("approve", "reject"):
            self._decide(kind)
        else:
            self._ask(text)

    def _decide(self, kind: str) -> None:
        w = self.waiting
        if not w:
            self.post("Nothing is waiting for an answer.")
            return
        if not self.conf().get("allow_approvals", True):
            self.post("Approvals from Teams are switched off — approve it in Star Desk on your PC.")
            return
        if self.running_tid:
            self.post("Still working — send <b>stop</b> to cancel.")
            return
        self.waiting = None
        try:
            if w["kind"] == "plan":
                gen = self.agent.stream_plan_decision(w["tid"], w["id"], "run" if kind == "approve" else "cancel")
            else:
                gen = self.agent.stream_approve(w["tid"], w["id"], kind)
        except Exception as e:
            self.post("Could not continue: " + html.escape(str(getattr(e, "message", e))[:300]))
            return
        self.post("Approved — continuing." if kind == "approve" else "Rejected.")
        self._start_run(w["tid"], gen, None)

    def _ask(self, text: str) -> None:
        if self.running_tid:
            self.post("Still working on the last request — send <b>stop</b> to cancel.")
            return
        try:
            tid = self._kv("thread_id") or ""
            if not tid or not self._thread_exists(tid):
                tid = self.agent.create_thread("💬 Teams")["thread_id"]
                self._kv("thread_id", tid)
            self.waiting = None  # a new request replaces an unanswered approval
            text, web, style = request_options(text)
            self._opts = {"web": web, "answer_style": style}
            gen = self.agent.stream_chat(tid, text, source="teams_chat", **self._opts)
        except Exception as e:
            self.post("Could not start: " + html.escape(str(getattr(e, "message", e))[:300]))
            return
        self._start_run(tid, gen, text)

    def _start_run(self, tid: str, gen: Any, text: str | None) -> None:
        """Drain the run in the background so polling (and "stop") keeps working meanwhile."""
        self.running_tid = tid
        t = threading.Thread(target=self._consume, args=(tid, gen, text), name="teams-chat-run", daemon=True)
        self._runner = t
        t.start()
        if self.sync:
            t.join()

    def _thread_exists(self, tid: str) -> bool:
        try:
            self.agent.get_thread(tid)
            return True
        except Exception:
            return False

    def _consume(self, tid: str, gen: Any, text: str | None = None) -> None:
        """Drain one run's events; post the answer, an approval request or the error back to Teams."""
        from core.scheduler import parse_sse

        self.running_tid = tid
        final, outputs, err, review = None, [], None, False
        try:
            for _ in range(2):
                for chunk in gen:
                    for ev, data in parse_sse(chunk):
                        if ev == "message.final":
                            final, outputs = data.get("text") or "", data.get("outputs") or []
                        elif ev == "error":
                            err = data.get("message") or "error"
                        elif ev == "pii.review":
                            review = True
                        elif ev == "approval.required":
                            acts = "; ".join(a.get("title", "") for a in data.get("actions") or [])[:300]
                            self.waiting = {"kind": "approval", "id": data.get("approval_id"), "tid": tid,
                                            "text": acts or "a risky step"}
                        elif ev == "plan.review":
                            steps = "<br>".join(f"{i + 1}. {html.escape(s.get('title', ''))}"
                                                for i, s in enumerate(data.get("steps") or []))
                            self.waiting = {"kind": "plan", "id": data.get("review_id"), "tid": tid,
                                            "text": "the plan", "steps": steps}
                if not (review and text):
                    break
                # online mode, "ask me" privacy guard: nobody is at the PC to choose, so mask (SPEC §38.4)
                review = False
                gen = self.agent.stream_chat(tid, text, source="teams_chat", pii_decision="mask",
                                             **self._opts)
        except Exception as e:
            err = str(getattr(e, "message", e))
        finally:
            self.running_tid = None
        try:
            if self.waiting and self.waiting.get("tid") == tid:
                w = self.waiting
                ask = ("Reply <b>approve</b> or <b>reject</b>." if self.conf().get("allow_approvals", True)
                       else "Approve it in Star Desk on your PC.")
                if w["kind"] == "plan":
                    self.post(f"Plan ready:<br>{w.get('steps', '')}<br>{ask}")
                else:
                    self.post(f"Approval needed: {html.escape(w['text'])}. {ask}")
            elif err:
                self.post("Failed: " + html.escape(err[:500]))
            else:
                self.post(self._reply(final or "Done.", outputs))
        except Exception as e:
            self.last_error = str(getattr(e, "message", e))[:300]

    def _reply(self, text: str, outputs: list[str]) -> str:
        c = self.conf()
        limit = int(c.get("max_reply_chars") or 3000)
        if c.get("mask_identifiers", True):
            from security import pii_guard as pii

            res = pii.mask(text, pii.Vault(), contacts=False)
            text = re.sub(r"\[([A-Z_]+)_\d+\]", r"[\1]", res.text)
        if len(text) > limit:
            text = text[:limit - 1] + "… (open Star Desk for the full answer)"
        body = to_html(text)
        if outputs:
            body += "<br><br>Files: " + ", ".join(html.escape(Path(o).name) for o in outputs[:10])
        return body

    # ---- thread --------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="teams-chat", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            wait = max(10, min(300, int(self.conf().get("poll_seconds") or 15)))
            if self.problem() is None:
                try:
                    self.poll_once()
                    self.last_error = None
                except Exception as e:
                    self.last_error = str(getattr(e, "message", e))[:300]
                    log.warning("teams chat poll: %s", self.last_error)
            self._wake.wait(wait)
            self._wake.clear()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def test(self) -> dict:
        p = self.problem()
        if p and p != "Teams chat is off":
            raise ValidationFailed(p)
        mid = self.post("Star Desk is connected. Send <b>help</b> to see what you can do.")
        return {"ok": True, "message_id": mid}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
