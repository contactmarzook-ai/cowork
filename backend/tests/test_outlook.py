"""Outlook bridge tested against a fake COM object model (real Outlook: pytest -m windows_outlook)."""
import sys
from datetime import datetime

import pytest

from tools import outlook as ol
from tools.base import classify_call, execute_call


class FakeAttachment:
    def __init__(self, name, data=b"%PDF-1.4 fake"):
        self.FileName, self.data = name, data

    def SaveAsFile(self, path):
        with open(path, "wb") as f:
            f.write(self.data)


class FakeColl:
    def __init__(self, items):
        self.items = items

    @property
    def Count(self):
        return len(self.items)

    def Item(self, i):
        return self.items[i - 1]

    def Add(self, x):
        if isinstance(x, str):
            if hasattr(self, "_folder_parent"):
                f = FakeFolder(x, self._folder_parent)
                self.items.append(f)
                return f
            self.items.append(FakeAttachment(x.split("/")[-1]))
            return self.items[-1]
        self.items.append(x)


class FakeMail:
    Class = 43
    _n = 0

    def __init__(self, ns, subject="", sender="a@b.com", body="", atts=(), received=None):
        FakeMail._n += 1
        self.ns, self.EntryID = ns, f"E{FakeMail._n}"
        self.Subject, self.SenderName, self.SenderEmailAddress, self.SenderEmailType = subject, sender, sender, "SMTP"
        self.Body, self.HTMLBody, self.To, self.CC = body, "", "", ""
        self.ReceivedTime = received or datetime(2026, 11, 1, 9, 0)
        self.UnRead = True
        self.Attachments = FakeColl([FakeAttachment(a) for a in atts])
        self.Parent = None
        self.saved = self.sent = self.deleted = False
        ns.items[self.EntryID] = self

    def Save(self):
        self.saved = True
        self.ns.drafts.append(self)

    def Send(self):
        self.sent = True

    def Delete(self):
        self.deleted = True

    def Move(self, folder):
        folder.Items.items.append(self)
        self.Parent.Items.items.remove(self)
        self.Parent = folder
        return self


class FakeItems(FakeColl):
    def __init__(self, items):
        super().__init__(items)
        self.restrict = None

    def Sort(self, *_a):
        self.items.sort(key=lambda m: m.ReceivedTime, reverse=True)

    def Restrict(self, flt):
        self.restrict = flt
        out = FakeItems([m for m in self.items if "invoice" not in flt.lower() or "invoice" in m.Subject.lower()])
        out.restrict = flt
        return out

    def GetFirst(self):
        self._i = 0
        return self.GetNext()

    def GetNext(self):
        if self._i < len(self.items):
            self._i += 1
            return self.items[self._i - 1]
        return None


class FakeFolder:
    def __init__(self, name, parent=None):
        self.Name, self.Parent = name, parent
        self.Items = FakeItems([])
        self.Folders = FakeColl([])
        self.Folders._folder_parent = self
        self.EntryID, self.StoreID = f"F-{name}", "S1"

    @property
    def FolderPath(self):
        return (self.Parent.FolderPath if self.Parent else "") + "\\" + self.Name


class FakeNS:
    def __init__(self):
        self.items, self.drafts = {}, []
        self.root = FakeFolder("Mailbox")
        self.inbox = FakeFolder("Inbox", self.root)
        self.root.Folders.items.append(self.inbox)
        self.DefaultStore = type("S", (), {"DisplayName": "me@contoso.com"})()
        self.CurrentProfileName = "Outlook"
        for subj, atts in (("Invoice March", ["inv.pdf", "notes.txt"]), ("Lunch", [])):
            m = FakeMail(self, subj, atts=atts)
            m.Parent = self.inbox
            self.inbox.Items.items.append(m)

    def GetDefaultFolder(self, n):
        return self.inbox

    def GetItemFromID(self, eid):
        return self.items[eid]

    def GetFolderFromID(self, fid, sid):
        return self.inbox


class FakeApp:
    def __init__(self):
        self.ns = FakeNS()

    def GetNamespace(self, _):
        return self.ns

    def CreateItem(self, _):
        return FakeMail(self.ns)


@pytest.fixture
def fake_outlook():
    app = FakeApp()
    old = ol.BRIDGE
    ol.set_bridge(ol.OutlookBridge(dispatcher=lambda: app))
    yield app
    ol.set_bridge(old)


def test_unavailable_off_windows():
    if sys.platform == "win32":
        pytest.skip("windows")
    b = ol.OutlookBridge()
    st = b.status()
    assert not st["available"] and "Windows" in st["reason"]
    assert not b.available()


def test_disabled_bridge_never_probes():
    calls = []
    b = ol.OutlookBridge(dispatcher=lambda: calls.append(1))
    b.enabled = False
    assert not b.available() and calls == []


def test_filter_builder():
    f = ol.build_filter(sender="o'brien", subject="Invoice", after="2026-01-15", unread=True, attachments=True)
    assert f.startswith("@SQL=") and "o''brien" in f and "urn:schemas:httpmail:subject" in f
    assert "datereceived" in f and "hasattachment\" = 1" in f and "read\" = 0" in f


def test_search_read_save_draft_send(ctx, workspace, fake_outlook):
    assert ol.BRIDGE.status()["available"]
    r = execute_call(ctx, "outlook_search", {"subject_contains": "invoice"})
    assert r.ok and len(r.data) == 1 and r.data[0]["subject"] == "Invoice March"
    eid = r.data[0]["entry_id"]
    r = execute_call(ctx, "outlook_read", {"entry_id": eid})
    assert r.data["attachments"] == ["inv.pdf", "notes.txt"]
    r = execute_call(ctx, "outlook_save_attachments", {"entry_id": eid, "dest_dir": "mail", "name_filter": ".pdf"})
    assert r.ok and (workspace / "mail" / "inv.pdf").exists() and len(r.outputs) == 1
    execute_call(ctx, "outlook_save_attachments", {"entry_id": eid, "dest_dir": "mail", "name_filter": ".pdf"})
    assert (workspace / "mail" / "inv (1).pdf").exists()
    # attachments outside the sandbox are refused
    r = execute_call(ctx, "outlook_save_attachments", {"entry_id": eid, "dest_dir": "/tmp/elsewhere"})
    assert not r.ok
    (workspace / "summary.pdf").write_bytes(b"%PDF")
    assert classify_call(ctx, "c", "outlook_create_draft", {"to": ["x@y.com"], "subject": "s", "body": "b"}).tier == 2
    r = execute_call(ctx, "outlook_create_draft", {"to": ["cfo@contoso.com"], "subject": "Q3 totals",
                                                   "body": "Hi,\nTotals attached.", "attachments": ["summary.pdf"]})
    assert r.ok and "not sent" in r.summary
    draft = fake_outlook.ns.drafts[0]
    assert draft.To == "cfo@contoso.com" and draft.Attachments.Count == 1 and not draft.sent
    assert classify_call(ctx, "s", "outlook_send_draft", {"entry_id": draft.EntryID}).tier == 3
    # undo of draft deletes it
    ctx.backup.register_undo_handler("outlook_draft_created", ol.undo_draft)
    ctx.backup.undo(r.op_id)
    assert draft.deleted


def test_move_creates_folder_and_undo(ctx, fake_outlook):
    ctx.backup.register_undo_handler("outlook_moved", ol.undo_move)
    eid = fake_outlook.ns.inbox.Items.items[0].EntryID
    r = execute_call(ctx, "outlook_move", {"entry_ids": [eid], "dest_folder": "Inbox/Invoices"})
    assert r.ok, r.summary
    assert fake_outlook.ns.items[eid].Parent.Name == "Invoices"
    ctx.backup.undo(r.op_id)
    assert fake_outlook.ns.items[eid].Parent.Name == "Inbox"


def test_search_returns_newest_first_after_filter(ctx, fake_outlook):
    ns = fake_outlook.ns
    old = FakeMail(ns, "Invoice January", received=datetime(2026, 1, 5))
    new = FakeMail(ns, "Invoice December", received=datetime(2026, 12, 1))
    for m in (old, new):
        m.Parent = ns.inbox
        ns.inbox.Items.items.append(m)
    r = execute_call(ctx, "outlook_search", {"subject_contains": "invoice"})
    subjects = [e["subject"] for e in r.data]
    assert subjects == ["Invoice December", "Invoice March", "Invoice January"]


def test_disconnect_detection():
    class ComErr(Exception):
        hresult = -2147417848  # RPC_E_DISCONNECTED

    assert ol._is_disconnected(ComErr())
    assert not ol._is_disconnected(ValueError("x"))
