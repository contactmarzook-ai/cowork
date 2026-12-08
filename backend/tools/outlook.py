"""Classic Outlook bridge via COM (SPEC §6.5).

All COM work runs on ONE dedicated STA thread (COM objects are apartment-bound). When Classic
Outlook is not available every tool returns a friendly message and the tools are hidden from
the model.
"""
from __future__ import annotations

import concurrent.futures as cf
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

from core.errors import OutlookUnavailable
from core.paths import IS_WINDOWS
from security.backup import unique_path
from tools.base import ToolContext, ToolResult, tool
from tools.preview import table_preview

log = logging.getLogger(__name__)

OL_MAIL_ITEM_CLASS = 43
OL_APPOINTMENT_CLASS = 26
OL_FOLDER_CALENDAR = 9
DEFAULT_FOLDERS = {"inbox": 6, "sent items": 5, "sent": 5, "drafts": 16, "deleted items": 3, "outbox": 4,
                   "junk": 23, "junk email": 23}


class OutlookBridge:
    """Owns the STA thread and the Outlook.Application COM object."""

    def __init__(self, dispatcher: Callable[[], Any] | None = None):
        self._dispatcher = dispatcher  # tests inject a fake Outlook.Application factory
        self._executor: cf.ThreadPoolExecutor | None = None
        self._app = None
        self._status: dict | None = None
        self._status_at = 0.0
        self.enabled = True  # mirrors settings outlook.enabled; when False we never touch COM

    # ---- thread ---------------------------------------------------------
    def _init_thread(self) -> None:
        if IS_WINDOWS and self._dispatcher is None:  # pragma: no cover - windows only
            import pythoncom  # type: ignore

            pythoncom.CoInitialize()

    def _exec(self) -> cf.ThreadPoolExecutor:
        if self._executor is None:
            self._executor = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="outlook-sta",
                                                   initializer=self._init_thread)
        return self._executor

    def call(self, fn: Callable[[Any, Any], Any], timeout: float = 60) -> Any:
        """Run ``fn(app, namespace)`` on the STA thread."""

        def run():
            try:
                app = self._get_app()
                return fn(app, app.GetNamespace("MAPI"))
            except OutlookUnavailable:
                raise
            except Exception as e:
                # Outlook was closed/restarted since we connected: reconnect once and retry
                if self._dispatcher is None and _is_disconnected(e):
                    self._app = None
                    app = self._get_app()
                    return fn(app, app.GetNamespace("MAPI"))
                raise

        try:
            return self._exec().submit(run).result(timeout=timeout)
        except cf.TimeoutError as e:
            raise OutlookUnavailable("Outlook did not respond. Is a dialog open in Outlook?") from e

    def _get_app(self):
        if self._app is not None:
            return self._app
        if self._dispatcher is not None:
            self._app = self._dispatcher()
            return self._app
        if not IS_WINDOWS:
            raise OutlookUnavailable("Outlook integration is only available on Windows")
        try:  # pragma: no cover - windows only
            import win32com.client  # type: ignore
        except ImportError as e:  # pragma: no cover
            raise OutlookUnavailable("pywin32 is not installed") from e
        try:  # pragma: no cover - windows only
            try:
                self._app = win32com.client.GetActiveObject("Outlook.Application")
            except Exception:
                self._app = win32com.client.Dispatch("Outlook.Application")
        except Exception as e:  # pragma: no cover
            raise OutlookUnavailable(f"Classic Outlook could not be started: {e}") from e
        return self._app

    # ---- status -----------------------------------------------------------
    @staticmethod
    def _progid_registered() -> bool:
        if not IS_WINDOWS:
            return False
        try:  # pragma: no cover - windows only
            import winreg

            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Outlook.Application\CLSID"))
            return True
        except OSError:
            return False

    def status(self, refresh: bool = False) -> dict:
        if self._status and not refresh and time.time() - self._status_at < 60:
            return self._status
        st: dict[str, Any] = {"available": False, "reason": None, "profile": None}
        if self._dispatcher is None:
            if not IS_WINDOWS:
                st["reason"] = "Outlook integration needs Windows with Classic Outlook."
            elif not self._progid_registered():
                st["reason"] = ("Classic Outlook is not installed. (The 'New Outlook' app cannot be automated; "
                                "switch back to Classic Outlook to use email features.)")
        if st["reason"] is None:
            try:
                def probe(app, ns):
                    store = ns.DefaultStore.DisplayName if ns.DefaultStore else None
                    return {"profile": getattr(ns, "CurrentProfileName", None), "default_store": store}

                st.update(self.call(probe, timeout=30))
                st["available"] = True
            except OutlookUnavailable as e:
                st["reason"] = e.message
            except Exception as e:
                st["reason"] = f"Outlook is installed but not usable: {e}"
                self._app = None
        self._status, self._status_at = st, time.time()
        return st

    def available(self) -> bool:
        if not self.enabled:
            return False
        try:
            return bool(self.status()["available"])
        except Exception:
            return False


def _is_disconnected(e: Exception) -> bool:
    """RPC_E_DISCONNECTED / RPC_S_SERVER_UNAVAILABLE / CO_E_OBJNOTCONNECTED and friends."""
    codes = {-2147417848, -2147023174, -2147220995, -2147418111, -2147023170}
    hresult = getattr(e, "hresult", None) or (e.args[0] if e.args and isinstance(e.args[0], int) else None)
    return hresult in codes


BRIDGE = OutlookBridge()


def _available() -> bool:
    return BRIDGE.available()


def set_bridge(bridge: OutlookBridge) -> None:
    global BRIDGE
    BRIDGE = bridge


def _bridge() -> OutlookBridge:
    if not BRIDGE.available():
        raise OutlookUnavailable(BRIDGE.status().get("reason") or "Classic Outlook is not available")
    return BRIDGE


# ---------------------------------------------------------------------------
# helpers (run on the STA thread)
# ---------------------------------------------------------------------------
def resolve_folder(ns, name: str | None):
    name = (name or "Inbox").strip().strip("/\\")
    key = name.lower()
    if key in DEFAULT_FOLDERS:
        return ns.GetDefaultFolder(DEFAULT_FOLDERS[key])
    parts = re.split(r"[/\\]", name)
    first = parts[0].lower()
    if first in DEFAULT_FOLDERS:
        folder = ns.GetDefaultFolder(DEFAULT_FOLDERS[first])
        rest = parts[1:]
    else:
        inbox = ns.GetDefaultFolder(6)
        # try under Inbox first, then the store root
        folder = _walk(inbox, parts)
        if folder is not None:
            return folder
        folder = inbox.Parent
        rest = parts
    found = _walk(folder, rest)
    if found is None:
        raise OutlookUnavailable(f"Outlook folder '{name}' not found")
    return found


def _walk(folder, parts: list[str]):
    cur = folder
    for p in parts:
        nxt = None
        for i in range(1, cur.Folders.Count + 1):
            f = cur.Folders.Item(i)
            if f.Name.lower() == p.lower():
                nxt = f
                break
        if nxt is None:
            return None
        cur = nxt
    return cur


def _q(s: str) -> str:
    return s.replace("'", "''").replace("%", "")


def _dasl_date(d: str) -> str:
    dt = datetime.fromisoformat(d)
    if dt.tzinfo is None:
        dt = dt.astimezone()  # local time
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")


def build_filter(sender=None, subject=None, body=None, after=None, before=None, unread=None, attachments=None) -> str:
    """DASL filter for ``Items.Restrict`` (dates in UTC)."""
    c = []
    if sender:
        s = _q(sender)
        c.append(f"(\"urn:schemas:httpmail:fromemail\" LIKE '%{s}%' OR \"urn:schemas:httpmail:fromname\" LIKE '%{s}%')")
    if subject:
        c.append(f"\"urn:schemas:httpmail:subject\" LIKE '%{_q(subject)}%'")
    if body:
        c.append(f"\"urn:schemas:httpmail:textdescription\" LIKE '%{_q(body)}%'")
    if after:
        c.append(f"\"urn:schemas:httpmail:datereceived\" >= '{_dasl_date(after)}'")
    if before:
        c.append(f"\"urn:schemas:httpmail:datereceived\" < '{_dasl_date(before)}'")
    if unread:
        c.append("\"urn:schemas:httpmail:read\" = 0")
    if attachments:
        c.append("\"urn:schemas:httpmail:hasattachment\" = 1")
    return "@SQL=" + " AND ".join(c) if c else ""


def _sender(item) -> str:
    try:
        if item.SenderEmailType == "EX":
            ex = item.Sender.GetExchangeUser()
            if ex is not None:
                return f"{item.SenderName} <{ex.PrimarySmtpAddress}>"
        return f"{item.SenderName} <{item.SenderEmailAddress}>"
    except Exception:
        return str(getattr(item, "SenderName", ""))


def _when(v) -> str | None:
    try:
        return v.strftime("%Y-%m-%d %H:%M") if v else None
    except Exception:
        return str(v)


def _summary(item) -> dict:
    body = (getattr(item, "Body", "") or "")
    return {"entry_id": item.EntryID, "subject": item.Subject, "sender": _sender(item),
            "received": _when(getattr(item, "ReceivedTime", None)),
            "has_attachments": item.Attachments.Count > 0, "unread": bool(getattr(item, "UnRead", False)),
            "snippet": re.sub(r"\s+", " ", body)[:200]}


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------
class SearchArgs(BaseModel):
    folder: str = Field("Inbox", description="Inbox, Sent Items, Drafts, or a path like Inbox/Projects")
    sender: Optional[str] = Field(None, description="Part of the sender name or email")
    subject_contains: Optional[str] = None
    body_contains: Optional[str] = None
    received_after: Optional[str] = Field(None, description="YYYY-MM-DD")
    received_before: Optional[str] = Field(None, description="YYYY-MM-DD")
    unread_only: bool = False
    has_attachments: Optional[bool] = None
    limit: int = Field(25, ge=1, le=200)


@tool("outlook_search", tier=1, risk="read", group="outlook", available=_available,
      summarize=lambda a: "Search Outlook " + a.folder + (f" from {a.sender}" if a.sender else ""))
def outlook_search(ctx: ToolContext, a: SearchArgs) -> ToolResult:
    """Search emails in Classic Outlook (cached/offline mailbox) by sender, subject, body text, date, unread or attachments."""
    flt = build_filter(a.sender, a.subject_contains, a.body_contains, a.received_after, a.received_before,
                       a.unread_only, a.has_attachments)

    def run(app, ns):
        folder = resolve_folder(ns, a.folder)
        items = folder.Items
        if flt:
            items = items.Restrict(flt)  # Restrict returns a new collection: sort AFTER filtering
        items.Sort("[ReceivedTime]", True)
        out = []
        item = items.GetFirst()
        while item is not None and len(out) < a.limit:
            if getattr(item, "Class", None) == OL_MAIL_ITEM_CLASS:
                out.append(_summary(item))
            item = items.GetNext()
        return folder.FolderPath, out

    path, emails = _bridge().call(run)
    rows = [[e["received"], e["sender"], e["subject"], "📎" if e["has_attachments"] else ""] for e in emails]
    from tools.preview import table_preview

    return ToolResult(True, f"Found {len(emails)} email(s) in {path}", data=emails,
                      preview=table_preview(["Received", "From", "Subject", ""], rows))


class ReadArgs(BaseModel):
    entry_id: str


@tool("outlook_read", tier=1, risk="read", group="outlook", available=_available, summarize=lambda a: "Read email")
def outlook_read(ctx: ToolContext, a: ReadArgs) -> ToolResult:
    """Read one email (full body text and attachment names) by its entry_id from outlook_search."""

    def run(app, ns):
        item = ns.GetItemFromID(a.entry_id)
        atts = [item.Attachments.Item(i).FileName for i in range(1, item.Attachments.Count + 1)]
        return {**_summary(item), "to": item.To, "cc": item.CC, "body": (item.Body or "")[:20000],
                "attachments": atts}

    e = _bridge().call(run)
    prev = {"kind": "email", "subject": e["subject"], "from": e["sender"], "to": [e["to"]] if e["to"] else [],
            "cc": [e["cc"]] if e["cc"] else [], "body_text": e["body"], "attachments": e["attachments"]}
    return ToolResult(True, f"Read email: {e['subject']}", data=e, preview=prev)


class SaveAttArgs(BaseModel):
    entry_id: str
    dest_dir: str = Field(..., description="Workspace folder to save into")
    name_filter: Optional[str] = Field(None, description="Only attachments whose name contains this, e.g. .pdf")


@tool("outlook_save_attachments", tier=2, risk="create", group="outlook", available=_available,
      summarize=lambda a: f"Save attachments → {Path(a.dest_dir).name}")
def outlook_save_attachments(ctx: ToolContext, a: SaveAttArgs) -> ToolResult:
    """Save an email's attachments into a workspace folder (never overwrites; adds (1), (2)... to names)."""
    dest = ctx.path(a.dest_dir, for_write=True)
    dest.mkdir(parents=True, exist_ok=True)
    op = ctx.begin_op("outlook_save_attachments", 2, a.model_dump())

    def run(app, ns):
        item = ns.GetItemFromID(a.entry_id)
        saved = []
        for i in range(1, item.Attachments.Count + 1):
            att = item.Attachments.Item(i)
            name = att.FileName
            if a.name_filter and a.name_filter.lower() not in name.lower():
                continue
            safe = re.sub(r'[\\/:*?"<>|]', "_", name)
            target = unique_path(dest / safe)
            ctx.sandbox.resolve(target)
            att.SaveAsFile(str(target))
            saved.append(str(target))
        return saved

    saved = _bridge().call(run)
    for s in saved:
        op.created(Path(s))
    return ToolResult(True, f"Saved {len(saved)} attachment(s) to {dest.name}", data={"files": saved}, outputs=saved,
                      op_id=op.commit(f"Saved {len(saved)} attachment(s) to {dest.name}") if saved else None)


class DraftArgs(BaseModel):
    to: list[str] = Field(..., min_length=1)
    cc: list[str] = Field(default_factory=list)
    subject: str
    body: str = Field(..., description="Plain text, or simple HTML")
    attachments: list[str] = Field(default_factory=list, description="Workspace file paths to attach")
    use_brand_kit: SkipJsonSchema[bool] = True  # Brand Kit defaults (SPEC §21.3); not shown to the model


def _signed_body(ctx: ToolContext | None, a: DraftArgs) -> str:
    if ctx is None or not getattr(a, "use_brand_kit", True):
        return a.body
    from core import brand

    return brand.apply_signature(a.body, brand.brand(ctx.settings).get("email_signature"))


def _email_preview(a: DraftArgs, ctx: ToolContext | None = None) -> dict:
    return {"kind": "email", "subject": a.subject, "to": a.to, "cc": a.cc, "body_text": _signed_body(ctx, a),
            "attachments": [Path(x).name for x in a.attachments]}


@tool("outlook_create_draft", tier=2, risk="create", group="outlook", available=_available,
      describe=lambda c, a: {"title": f"Create draft to {', '.join(a.to)}", "preview": _email_preview(a, c)},
      editable_fields=["to", "cc", "subject", "body"], summarize=lambda a: f"Draft email: {a.subject}")
def outlook_create_draft(ctx: ToolContext, a: DraftArgs) -> ToolResult:
    """Create an email draft in Outlook's Drafts folder (it is NOT sent). The user can review and send it from Outlook."""
    atts = [str(ctx.path(p, must_exist=True)) for p in a.attachments]
    body = _signed_body(ctx, a)
    op = ctx.begin_op("outlook_create_draft", 2, a.model_dump())

    def run(app, ns):
        mail = app.CreateItem(0)
        mail.To = "; ".join(a.to)
        if a.cc:
            mail.CC = "; ".join(a.cc)
        mail.Subject = a.subject
        if re.search(r"<(p|br|div|table|b|ul|html)\b", body, re.I):
            mail.HTMLBody = body
        else:
            mail.Body = body
        for p in atts:
            mail.Attachments.Add(p)
        mail.Save()
        return mail.EntryID

    entry_id = _bridge().call(run)
    op.external("outlook_draft_created", entry_id, subject=a.subject)
    signed = body != a.body
    return ToolResult(True, f"Draft '{a.subject}' saved in Outlook Drafts (not sent)"
                      + (" with your signature" if signed else ""),
                      data={"entry_id": entry_id, **({"brand": ["signature"]} if signed else {})},
                      preview=_email_preview(a, ctx), op_id=op.commit(f"Created Outlook draft '{a.subject}'"))


class SendArgs(BaseModel):
    entry_id: str = Field(..., description="entry_id of a draft created with outlook_create_draft")


def _describe_send(ctx: ToolContext, a: SendArgs) -> dict:
    def run(app, ns):
        m = ns.GetItemFromID(a.entry_id)
        atts = [m.Attachments.Item(i).FileName for i in range(1, m.Attachments.Count + 1)]
        if getattr(m, "Class", OL_MAIL_ITEM_CLASS) == OL_APPOINTMENT_CLASS:  # meeting invite
            return {"subject": m.Subject, "to": m.RequiredAttendees or "", "cc": m.OptionalAttendees or "",
                    "body": (m.Body or "")[:5000], "attachments": atts, "invite": True,
                    "when": f"{_when(m.Start)} – {_when(m.End)}", "location": m.Location or ""}
        return {"subject": m.Subject, "to": m.To, "cc": m.CC, "body": (m.Body or "")[:5000], "attachments": atts}

    e = _bridge().call(run)
    if e.get("invite"):
        return {"title": f"SEND meeting invite to {e['to']}",
                "details": {"attendees": e["to"], "optional": e["cc"], "subject": e["subject"], "when": e["when"],
                            "location": e["location"], "note": "Sent invites cannot be undone"},
                "preview": {"kind": "email", "subject": e["subject"], "to": [e["to"]], "cc": [e["cc"]] if e["cc"] else [],
                            "body_text": f"When: {e['when']}\nWhere: {e['location']}\n\n{e['body']}", "attachments": []}}
    return {"title": f"SEND email to {e['to']}", "details": {"to": e["to"], "cc": e["cc"], "subject": e["subject"],
                                                             "attachments": e["attachments"],
                                                             "note": "Sent email cannot be undone"},
            "preview": {"kind": "email", "subject": e["subject"], "to": [e["to"]], "cc": [e["cc"]] if e["cc"] else [],
                        "body_text": e["body"], "attachments": e["attachments"]}}


@tool("outlook_send_draft", tier=3, risk="send", group="outlook", available=_available, describe=_describe_send,
      summarize=lambda a: "Send email")
def outlook_send_draft(ctx: ToolContext, a: SendArgs) -> ToolResult:
    """Send a previously created email draft or draft meeting invite. Only use when the user explicitly asked to send.
    Always requires approval."""

    def run(app, ns):
        m = ns.GetItemFromID(a.entry_id)
        subj = m.Subject
        m.Send()
        return subj

    subj = _bridge().call(run)
    op = ctx.begin_op("outlook_send_draft", 3, a.model_dump())
    return ToolResult(True, f"Sent '{subj}'", op_id=op.commit(f"Sent email '{subj}' (cannot be undone)"))


class MoveArgs(BaseModel):
    entry_ids: list[str] = Field(..., min_length=1)
    dest_folder: str = Field(..., description="e.g. Inbox/Invoices (created if missing)")


@tool("outlook_move", tier=3, risk="move", group="outlook", available=_available,
      describe=lambda c, a: {"title": f"Move {len(a.entry_ids)} email(s) to {a.dest_folder}"},
      summarize=lambda a: f"Move {len(a.entry_ids)} email(s) → {a.dest_folder}")
def outlook_move(ctx: ToolContext, a: MoveArgs) -> ToolResult:
    """Move emails to another Outlook folder (creates the folder if needed). Requires approval."""
    op = ctx.begin_op("outlook_move", 3, a.model_dump())

    def run(app, ns):
        try:
            dest = resolve_folder(ns, a.dest_folder)
        except OutlookUnavailable:
            parts = re.split(r"[/\\]", a.dest_folder.strip("/\\"))
            parent = resolve_folder(ns, "/".join(parts[:-1])) if len(parts) > 1 else ns.GetDefaultFolder(6)
            dest = parent.Folders.Add(parts[-1])
        moved = []
        for eid in a.entry_ids:
            item = ns.GetItemFromID(eid)
            src = item.Parent
            new = item.Move(dest)
            moved.append({"new_entry_id": new.EntryID, "from_folder_id": src.EntryID, "from_store_id": src.StoreID,
                          "subject": new.Subject})
        return dest.FolderPath, moved

    path, moved = _bridge().call(run)
    for m in moved:
        op.external("outlook_moved", m["new_entry_id"], from_folder_id=m["from_folder_id"],
                    from_store_id=m["from_store_id"])
    return ToolResult(True, f"Moved {len(moved)} email(s) to {path}", data=moved,
                      op_id=op.commit(f"Moved {len(moved)} email(s) to {path}"))


class ListFoldersArgs(BaseModel):
    depth: int = Field(2, ge=1, le=4)


@tool("outlook_list_folders", tier=1, risk="read", group="outlook", available=_available,
      summarize=lambda a: "List Outlook folders")
def outlook_list_folders(ctx: ToolContext, a: ListFoldersArgs) -> ToolResult:
    """List the mail folders of the default Outlook mailbox."""

    def run(app, ns):
        root = ns.GetDefaultFolder(6).Parent
        out = []

        def rec(f, d):
            for i in range(1, f.Folders.Count + 1):
                sub = f.Folders.Item(i)
                out.append({"path": sub.FolderPath, "items": sub.Items.Count})
                if d < a.depth:
                    rec(sub, d + 1)

        rec(root, 1)
        return out

    folders = _bridge().call(run)
    return ToolResult(True, f"{len(folders)} folder(s)", data=folders)


# ---------------------------------------------------------------------------
# calendar (SPEC §15.5)
# ---------------------------------------------------------------------------
def _jet_date(dt: datetime) -> str:
    """Jet ``Restrict`` date literal; the US format is accepted by Outlook on every locale."""
    return dt.strftime("%m/%d/%Y %I:%M %p")


def event_range(rng: str, start: str | None = None, end: str | None = None,
                now: datetime | None = None) -> tuple[datetime, datetime]:
    now = now or datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if rng == "today":
        return today, today + timedelta(days=1)
    if rng == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=2)
    if rng == "this_week":
        monday = today - timedelta(days=today.weekday())
        return monday, monday + timedelta(days=7)
    if rng == "next_week":
        monday = today - timedelta(days=today.weekday()) + timedelta(days=7)
        return monday, monday + timedelta(days=7)
    if not start:
        raise ValueError("range='custom' needs start (and optionally end) as ISO dates, e.g. 2026-12-14")
    s = datetime.fromisoformat(start).replace(tzinfo=None)
    e = datetime.fromisoformat(end).replace(tzinfo=None) if end else s + timedelta(days=1)
    if len(end or "") == 10:  # a bare end date means "through that day"
        e = e + timedelta(days=1)
    if e <= s:
        raise ValueError("end must be after start")
    return s, e


def _naive(v) -> datetime | None:
    try:
        return datetime(v.year, v.month, v.day, v.hour, v.minute)
    except Exception:
        return None


def _attendees(v) -> list[str]:
    return [x.strip() for x in str(v or "").split(";") if x.strip()]


def _event(item) -> dict:
    def g(name, default=None):
        try:
            return getattr(item, name)
        except Exception:
            return default

    busy = {0: "free", 1: "tentative", 2: "busy", 3: "out of office", 4: "working elsewhere"}
    return {"entry_id": g("EntryID"), "subject": g("Subject", ""), "start": _when(g("Start")), "end": _when(g("End")),
            "all_day": bool(g("AllDayEvent", False)), "location": g("Location", "") or "",
            "organizer": g("Organizer", "") or "", "required": _attendees(g("RequiredAttendees")),
            "optional": _attendees(g("OptionalAttendees")), "recurring": bool(g("IsRecurring", False)),
            "busy_status": busy.get(g("BusyStatus"), None)}


class EventsArgs(BaseModel):
    range: str = Field("today", description="today | tomorrow | this_week | next_week | custom")
    start: Optional[str] = Field(None, description="For range=custom: ISO date/time, e.g. 2026-12-14")
    end: Optional[str] = Field(None, description="For range=custom: ISO date/time (inclusive if a date)")
    subject_contains: Optional[str] = None
    limit: int = Field(50, ge=1, le=200)


@tool("outlook_list_events", tier=1, risk="read", group="calendar", available=_available,
      summarize=lambda a: f"List calendar ({a.range})")
def outlook_list_events(ctx: ToolContext, a: EventsArgs) -> ToolResult:
    """List Outlook calendar events (meetings/appointments) for today, tomorrow, this or next week, or custom dates:
    subject, time, location, organizer and attendees."""
    rng = a.range.strip().lower().replace(" ", "_")
    if rng not in ("today", "tomorrow", "this_week", "next_week", "custom"):
        return ToolResult(False, "range must be today, tomorrow, this_week, next_week or custom")
    try:
        lo, hi = event_range(rng, a.start, a.end)
    except ValueError as e:
        return ToolResult(False, str(e))
    flt = f"[Start] < '{_jet_date(hi)}' AND [End] > '{_jet_date(lo)}'"

    def run(app, ns):
        folder = ns.GetDefaultFolder(OL_FOLDER_CALENDAR)
        items = folder.Items
        items.Sort("[Start]")
        items.IncludeRecurrences = True  # must be set after Sort and before Restrict
        items = items.Restrict(flt)
        out, scanned = [], 0
        it = items.GetFirst()
        while it is not None and len(out) < a.limit and scanned < 5000:
            scanned += 1
            ev = _event(it)
            s, e = _naive(it.Start), _naive(it.End)
            ok = s is None or e is None or (s < hi and e > lo)  # double-check the filter
            if ok and a.subject_contains and a.subject_contains.lower() not in (ev["subject"] or "").lower():
                ok = False
            if ok:
                out.append(ev)
            it = items.GetNext()
        return out

    events = _bridge().call(run)
    label = f"{lo:%a %d %b}" + ("" if hi - lo <= timedelta(days=1) else f" – {(hi - timedelta(minutes=1)):%a %d %b}")
    rows = [[e["start"], e["end"], e["subject"], e["location"], e["organizer"]] for e in events]
    return ToolResult(True, f"{len(events)} event(s) {label}", data={"from": _when(lo), "to": _when(hi), "events": events},
                      preview=table_preview(["start", "end", "subject", "location", "organizer"], rows))


class InviteArgs(BaseModel):
    subject: str
    start: str = Field(..., description="ISO date/time in local time, e.g. 2026-12-14T15:00")
    end: Optional[str] = Field(None, description="ISO end time (or use duration_minutes)")
    duration_minutes: int = Field(30, ge=5, le=24 * 60)
    required: list[str] = Field(..., min_length=1, description="Attendee email addresses")
    optional: list[str] = Field(default_factory=list)
    location: Optional[str] = None
    body: Optional[str] = Field(None, description="Agenda / description")


def _invite_times(a: InviteArgs) -> tuple[datetime, datetime]:
    s = datetime.fromisoformat(a.start).replace(tzinfo=None)
    e = datetime.fromisoformat(a.end).replace(tzinfo=None) if a.end else s + timedelta(minutes=a.duration_minutes)
    if e <= s:
        raise ValueError("end must be after start")
    return s, e


def _invite_preview(a: InviteArgs) -> dict:
    try:
        s, e = _invite_times(a)
        when = f"{s:%a %d %b %Y %H:%M} – {e:%H:%M}"
    except ValueError:
        when = a.start
    return {"kind": "email", "subject": a.subject, "to": a.required, "cc": a.optional,
            "body_text": f"Meeting invite (draft)\nWhen: {when}\nWhere: {a.location or '-'}\n\n{a.body or ''}",
            "attachments": []}


@tool("outlook_create_draft_invite", tier=2, risk="create", group="calendar", available=_available,
      describe=lambda c, a: {"title": f"Create draft meeting invite: {a.subject}", "preview": _invite_preview(a)},
      editable_fields=["subject", "start", "end", "required", "optional", "location", "body"],
      summarize=lambda a: f"Draft invite: {a.subject}")
def outlook_create_draft_invite(ctx: ToolContext, a: InviteArgs) -> ToolResult:
    """Save a DRAFT meeting invite in the Outlook calendar (it is NOT sent). Sending it later needs outlook_send_draft
    and the user's approval."""
    try:
        start, end = _invite_times(a)
    except ValueError as e:
        return ToolResult(False, f"Invalid time: {e}")
    op = ctx.begin_op("outlook_create_draft_invite", 2, a.model_dump())

    def run(app, ns):
        appt = app.CreateItem(1)  # olAppointmentItem
        appt.MeetingStatus = 1  # olMeeting → becomes an invite with attendees
        appt.Subject = a.subject
        appt.Start = start
        appt.End = end
        if a.location:
            appt.Location = a.location
        if a.body:
            appt.Body = a.body
        for addr in a.required:
            appt.Recipients.Add(addr).Type = 1  # olRequired
        for addr in a.optional:
            appt.Recipients.Add(addr).Type = 2  # olOptional
        try:
            appt.Recipients.ResolveAll()
        except Exception:
            pass
        appt.Save()
        return appt.EntryID

    entry_id = _bridge().call(run)
    op.external("outlook_draft_created", entry_id, subject=a.subject)
    return ToolResult(True, f"Draft invite '{a.subject}' saved in the calendar for {start:%a %d %b %H:%M} (not sent)",
                      data={"entry_id": entry_id, "start": _when(start), "end": _when(end)},
                      preview=_invite_preview(a), op_id=op.commit(f"Created draft meeting invite '{a.subject}'"))


# ---------------------------------------------------------------------------
# undo handlers (registered by the app at startup)
# ---------------------------------------------------------------------------
def undo_draft(row: dict) -> None:
    def run(app, ns):
        ns.GetItemFromID(row["path"]).Delete()

    _bridge().call(run)


def undo_move(row: dict) -> None:
    extra = row["extra"]

    def run(app, ns):
        folder = ns.GetFolderFromID(extra["from_folder_id"], extra["from_store_id"])
        ns.GetItemFromID(row["path"]).Move(folder)

    _bridge().call(run)
