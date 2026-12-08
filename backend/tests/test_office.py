"""v1.1 Sub-phase A: Word, PowerPoint, archives, Outlook calendar, dynamic tool filtering (SPEC §15)."""
import zipfile
from datetime import datetime

import docx
import pytest
from pptx import Presentation

from agent.graph import schema_tokens, select_tools
from tools import outlook as ol
from tools.base import REGISTRY, classify_call, execute_call, load_all_tools

load_all_tools()


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------
def test_word_create_markdown_and_read_back(ctx, workspace):
    md = ("# Decisions\nWe agreed on **Q1 budget** of 50,000.\n\n## Action items\n- Priya: send tracker\n- Ravi: book room\n\n"
          "1. Review\n2. Approve\n\n| Owner | Task | Due |\n|---|---|---|\n| Priya | Tracker | 12 Dec |\n| Ravi | Room | 15 Dec |")
    c = classify_call(ctx, "c", "word_create", {"output_path": "minutes.docx", "content": md})
    assert c.tier == 2 and c.error is None
    r = execute_call(ctx, "word_create", {"output_path": "minutes.docx", "title": "Weekly sync",
                                          "subtitle": "8 Dec 2026", "content": md})
    assert r.ok, r.summary
    p = workspace / "minutes.docx"
    d = docx.Document(str(p))
    styles = [x.style.name for x in d.paragraphs]
    assert "Title" in styles and "Heading 1" in styles and "Heading 2" in styles
    assert "List Bullet" in styles and "List Number" in styles
    assert any(run.bold and run.text == "Q1 budget" for par in d.paragraphs for run in par.runs)
    assert len(d.tables) == 1 and d.tables[0].rows[1].cells[0].text == "Priya"
    # read it back through the tool
    r = execute_call(ctx, "word_read", {"path": "minutes.docx"})
    assert r.ok and "Decisions" in r.data["headings"] and r.data["tables"] == 1
    kinds = [b["type"] for b in r.data["blocks"]]
    assert kinds.index("heading") < kinds.index("table")
    tbl = next(b for b in r.data["blocks"] if b["type"] == "table")
    assert tbl["columns"] == ["Owner", "Task", "Due"] and tbl["rows"][1][0] == "Ravi"
    # existing output → Tier 3 overwrite; undo restores
    c = classify_call(ctx, "c", "word_create", {"output_path": "minutes.docx", "content": "x"})
    assert c.tier == 3 and c.risk == "overwrite"


def test_word_create_sections_and_template(ctx, workspace):
    tpl = docx.Document()
    tpl.sections[0].header.paragraphs[0].text = "ACME Corp — Letterhead"
    tpl.add_paragraph("old body to be cleared")
    tpl.save(str(workspace / "letterhead.docx"))
    r = execute_call(ctx, "word_create", {
        "output_path": "report.docx", "title": "Status", "template_path": "letterhead.docx",
        "sections": [{"heading": "Summary", "paragraphs": ["All good."], "bullets": ["a", "b"],
                      "table": {"columns": ["Item", "Amount"], "rows": [["x", 1200.5]]}}]})
    assert r.ok, r.summary
    d = docx.Document(str(workspace / "report.docx"))
    assert d.sections[0].header.paragraphs[0].text == "ACME Corp — Letterhead"
    assert "old body to be cleared" not in [x.text for x in d.paragraphs]
    assert d.tables[0].rows[1].cells[1].text == "1,200.50"
    assert not execute_call(ctx, "word_create", {"output_path": "x.txt", "content": "a"}).ok


def _template(path):
    d = docx.Document()
    p = d.add_paragraph()
    # Word often splits a placeholder across runs with different formatting
    r1 = p.add_run("Dear {{cli")
    r1.bold = True
    p.add_run("ent_")
    p.add_run("name}}, your NOC no. {{noc_no}} is approved.")
    d.sections[0].header.paragraphs[0].text = "Ref {{noc_no}}"
    t = d.add_table(rows=2, cols=3)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text, t.rows[0].cells[2].text = "Item", "Qty", "Amount"
    t.rows[1].cells[0].text = "{{items.name}}"
    t.rows[1].cells[1].text = "{{items.qty}}"
    t.rows[1].cells[2].text = "{{items.amount}}"
    d.add_paragraph("Signed: {{signatory}}")
    d.save(str(path))


def test_word_fill_template_split_runs_tables_headers(ctx, workspace):
    _template(workspace / "noc_template.docx")
    r = execute_call(ctx, "word_read", {"path": "noc_template.docx"})
    assert set(r.data["placeholders"]) >= {"client_name", "noc_no", "items.name", "signatory"}
    before = (workspace / "noc_template.docx").read_bytes()
    r = execute_call(ctx, "word_fill_template", {
        "template_path": "noc_template.docx", "values": {"client_name": "Acme Ltd", "noc_no": "NOC-17", "unused": "x"},
        "tables": {"items": [{"name": "Laptop", "qty": 2, "amount": "1,500"}, {"name": "Mouse", "qty": 5, "amount": "75"}]}})
    assert r.ok, r.summary
    out = workspace / "noc_template_filled.docx"
    assert r.data["path"] == str(out) and (workspace / "noc_template.docx").read_bytes() == before
    assert "signatory" in r.data["missing"] and "unused" in r.data["unused"]
    d = docx.Document(str(out))
    first = d.paragraphs[0]
    assert first.text == "Dear Acme Ltd, your NOC no. NOC-17 is approved."
    assert first.runs[0].bold and first.runs[0].text == "Dear Acme Ltd"  # formatting of the first run kept
    assert d.sections[0].header.paragraphs[0].text == "Ref NOC-17"
    rows = [[c.text for c in row.cells] for row in d.tables[0].rows]
    assert rows == [["Item", "Qty", "Amount"], ["Laptop", "2", "1,500"], ["Mouse", "5", "75"]]
    assert "Signed: {{signatory}}" in [p.text for p in d.paragraphs]  # missing values stay visible
    # the template can never be the output
    r = execute_call(ctx, "word_fill_template", {"template_path": "noc_template.docx",
                                                 "output_path": "noc_template.docx", "values": {}})
    assert not r.ok


def test_word_fill_list_rows_and_undo(ctx, workspace):
    _template(workspace / "t.docx")
    r = execute_call(ctx, "word_fill_template", {"template_path": "t.docx", "output_path": "out/filled.docx",
                                                 "values": {"client_name": "B"},
                                                 "tables": {"items": [["Pen", 1, "2"]]}})
    assert r.ok
    d = docx.Document(str(workspace / "out" / "filled.docx"))
    assert [c.text for c in d.tables[0].rows[1].cells] == ["Pen", "1", "2"]
    ctx.backup.undo(r.op_id)
    assert not (workspace / "out" / "filled.docx").exists()


# ---------------------------------------------------------------------------
# PowerPoint
# ---------------------------------------------------------------------------
def test_ppt_create_and_read(ctx, workspace):
    bullets = [f"Point {i}" for i in range(14)]
    rows = [[f"R{i}", i * 10.0] for i in range(15)]
    args = {"output_path": "status.pptx", "title": "Weekly status", "subtitle": "Week 49",
            "slides": [{"title": "Highlights", "bullets": ["Shipped v1.1", {"text": "Word + PPT", "level": 1}],
                        "notes": "Mention the team"},
                       {"title": "Many points", "bullets": bullets},
                       {"title": "Numbers", "table": {"columns": ["Region", "Sales"], "rows": rows}},
                       {"title": "Next steps", "kind": "section"},
                       {"title": "Summary", "kind": "summary", "bullets": ["On track"]}]}
    assert classify_call(ctx, "c", "ppt_create", args).tier == 2
    r = execute_call(ctx, "ppt_create", args)
    assert r.ok, r.summary
    prs = Presentation(str(workspace / "status.pptx"))
    assert abs(prs.slide_width / prs.slide_height - 16 / 9) < 0.01
    # title + highlights + 2 bullet slides (14 > 10) + 2 table slides (15 > 12) + section + summary
    assert len(prs.slides) == 8 and r.data["slides"] == 8
    r = execute_call(ctx, "ppt_read", {"path": "status.pptx"})
    slides = r.data["slides"]
    assert slides[0]["title"] == "Weekly status"
    assert slides[1]["title"] == "Highlights" and slides[1]["notes"] == "Mention the team"
    assert {"text": "Word + PPT", "level": 1} in slides[1]["bullets"]
    assert slides[3]["title"] == "Many points (cont.)" and len(slides[3]["bullets"]) == 4
    assert slides[4]["tables"][0]["columns"] == ["Region", "Sales"] and len(slides[4]["tables"][0]["rows"]) == 12
    assert slides[5]["title"] == "Numbers (cont.)"
    assert r.preview["kind"] == "text" and "Slide 2: Highlights" in r.preview["text"]
    assert classify_call(ctx, "c", "ppt_create", args).tier == 3  # now exists → overwrite


def test_ppt_create_with_template(ctx, workspace):
    tpl = Presentation()
    tpl.slides.add_slide(tpl.slide_layouts[1]).shapes.title.text = "template slide"
    tpl.save(str(workspace / "brand.pptx"))
    r = execute_call(ctx, "ppt_create", {"output_path": "deck.pptx", "title": "T", "template_path": "brand.pptx",
                                         "slides": [{"title": "A", "bullets": ["x"]}]})
    assert r.ok, r.summary
    titles = [s.shapes.title.text for s in Presentation(str(workspace / "deck.pptx")).slides]
    assert titles == ["T", "A"]  # template's own slides removed, its layouts reused


# ---------------------------------------------------------------------------
# Archives
# ---------------------------------------------------------------------------
def test_zip_create_and_extract_roundtrip(ctx, workspace):
    (workspace / "docs" / "sub").mkdir(parents=True)
    (workspace / "docs" / "a.txt").write_text("A")
    (workspace / "docs" / "sub" / "b.txt").write_text("B")
    (workspace / "docs" / ".cowork_history").mkdir()
    (workspace / "docs" / ".cowork_history" / "secret.bak").write_text("x")
    (workspace / "single.csv").write_text("x,y\n1,2\n")
    r = execute_call(ctx, "zip_create", {"paths": ["docs", "single.csv"], "output_path": "bundle.zip"})
    assert r.ok, r.summary
    with zipfile.ZipFile(workspace / "bundle.zip") as zf:
        names = sorted(zf.namelist())
    assert names == ["docs/a.txt", "docs/sub/b.txt", "single.csv"]
    assert classify_call(ctx, "c", "zip_extract", {"path": "bundle.zip"}).tier == 2
    r = execute_call(ctx, "zip_extract", {"path": "bundle.zip"})
    assert r.ok, r.summary
    out = workspace / "bundle"
    assert (out / "docs" / "sub" / "b.txt").read_text() == "B" and r.data["count"] == 3
    # extracting again goes to a new folder, never over the first one
    r2 = execute_call(ctx, "zip_extract", {"path": "bundle.zip", "members": ["*.csv"]})
    assert r2.ok and r2.data["dest_dir"] != str(out) and r2.data["count"] == 1
    # undo removes everything that was extracted, including the folders
    ctx.backup.undo(r.op_id)
    assert not out.exists()


def test_zip_extract_into_existing_folder_is_tier3_when_overwriting(ctx, workspace):
    with zipfile.ZipFile(workspace / "u.zip", "w") as zf:
        zf.writestr("a.txt", "new")
    (workspace / "dest").mkdir()
    assert classify_call(ctx, "c", "zip_extract", {"path": "u.zip", "dest_dir": "dest"}).tier == 2
    (workspace / "dest" / "a.txt").write_text("old")
    c = classify_call(ctx, "c", "zip_extract", {"path": "u.zip", "dest_dir": "dest"})
    assert c.tier == 3 and c.risk == "overwrite"
    r = execute_call(ctx, "zip_extract", {"path": "u.zip", "dest_dir": "dest"})
    assert r.ok and (workspace / "dest" / "a.txt").read_text() == "new"
    ctx.backup.undo(r.op_id)
    assert (workspace / "dest" / "a.txt").read_text() == "old"


@pytest.mark.parametrize("name", ["../evil.txt", "a/../../evil.txt", "/etc/evil.txt", "C:/evil.txt",
                                  "C:\\Windows\\evil.txt", "..\\evil.txt", ".cowork_history/x.txt", "a/b:stream"])
def test_zip_slip_is_refused_before_writing(ctx, workspace, name):
    z = workspace / "bad.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("ok.txt", "fine")
        zf.writestr(zipfile.ZipInfo(name), "pwned")
    r = execute_call(ctx, "zip_extract", {"path": "bad.zip"})
    assert not r.ok
    assert not (workspace / "bad").exists()  # nothing was written, not even the good entry
    assert not (workspace.parent / "evil.txt").exists()


def test_zip_symlink_and_bomb_refused(ctx, workspace, monkeypatch):
    z = workspace / "link.zip"
    info = zipfile.ZipInfo("link")
    info.external_attr = (0o120777 << 16)
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr(info, "/etc/passwd")
    r = execute_call(ctx, "zip_extract", {"path": "link.zip"})
    assert not r.ok and "symbolic link" in r.summary
    from tools import files

    monkeypatch.setattr(files, "ZIP_MAX_TOTAL", 1000)
    with zipfile.ZipFile(workspace / "big.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("zeros.bin", b"\0" * 5000)
    r = execute_call(ctx, "zip_extract", {"path": "big.zip"})
    assert not r.ok and "2 GB" in r.summary


def test_zip_extract_outside_workspace_refused(ctx, workspace, tmp_path):
    with zipfile.ZipFile(workspace / "u.zip", "w") as zf:
        zf.writestr("a.txt", "x")
    r = execute_call(ctx, "zip_extract", {"path": "u.zip", "dest_dir": str(tmp_path / "outside")})
    assert not r.ok and not (tmp_path / "outside").exists()


# ---------------------------------------------------------------------------
# Outlook calendar (fake COM)
# ---------------------------------------------------------------------------
class FakeRecipient:
    def __init__(self, addr):
        self.Address, self.Type = addr, 1


class FakeRecipients:
    def __init__(self):
        self.items = []

    def Add(self, addr):
        r = FakeRecipient(addr)
        self.items.append(r)
        return r

    def ResolveAll(self):
        return True


class FakeAppt:
    Class = 26
    _n = 0

    def __init__(self, store, subject="", start=None, end=None, organizer="Boss", req="", opt="", location=""):
        FakeAppt._n += 1
        self.store, self.EntryID = store, f"A{FakeAppt._n}"
        self.Subject, self.Start, self.End = subject, start, end
        self.Organizer, self.Location, self.Body = organizer, location, ""
        self._req, self._opt = req, opt
        self.AllDayEvent, self.IsRecurring, self.BusyStatus, self.MeetingStatus = False, False, 2, 0
        self.Recipients = FakeRecipients()
        self.Attachments = type("A", (), {"Count": 0})()
        self.saved = self.sent = self.deleted = False
        store.items[self.EntryID] = self

    @property
    def RequiredAttendees(self):
        return self._req or "; ".join(r.Address for r in self.Recipients.items if r.Type == 1)

    @property
    def OptionalAttendees(self):
        return self._opt or "; ".join(r.Address for r in self.Recipients.items if r.Type == 2)

    def Save(self):
        self.saved = True
        self.store.calendar.append(self)

    def Send(self):
        self.sent = True

    def Delete(self):
        self.deleted = True


class FakeCalItems:
    def __init__(self, items):
        self.items, self.sorted, self.IncludeRecurrences, self.filter = list(items), None, False, None

    def Sort(self, key):
        self.sorted = key
        self.items.sort(key=lambda a: a.Start)

    def Restrict(self, flt):
        assert self.sorted == "[Start]" and self.IncludeRecurrences  # required order for recurrences
        out = FakeCalItems(self.items)  # the tool re-checks dates itself
        out.filter = flt
        FakeCalItems.last_filter = flt
        return out

    def GetFirst(self):
        self._i = 0
        return self.GetNext()

    def GetNext(self):
        if self._i < len(self.items):
            self._i += 1
            return self.items[self._i - 1]
        return None


class FakeCalStore:
    def __init__(self):
        self.items, self.calendar = {}, []

    def GetDefaultFolder(self, n):
        assert n == 9
        return type("Cal", (), {"Items": FakeCalItems(self.calendar)})()

    def GetItemFromID(self, eid):
        return self.items[eid]


class FakeCalApp:
    def __init__(self):
        self.ns = FakeCalStore()
        self.ns.CurrentProfileName = "Outlook"
        self.ns.DefaultStore = type("S", (), {"DisplayName": "me@contoso.com"})()

    def GetNamespace(self, _):
        return self.ns

    def CreateItem(self, kind):
        assert kind == 1
        return FakeAppt(self.ns)


@pytest.fixture
def fake_calendar():
    app = FakeCalApp()
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    today = now.replace(hour=10)
    for subj, start, hours in (("Standup", today, 0.5), ("Budget review", today.replace(hour=15), 1),
                               ("Far future", datetime(2099, 1, 1, 9), 1)):
        from datetime import timedelta

        a = FakeAppt(app.ns, subj, start, start + timedelta(hours=hours), req="priya@x.com; ravi@x.com",
                     location="Room 4")
        app.ns.calendar.append(a)
    old = ol.BRIDGE
    ol.set_bridge(ol.OutlookBridge(dispatcher=lambda: app))
    yield app
    ol.set_bridge(old)


def test_event_ranges():
    now = datetime(2026, 12, 9, 14, 30)  # a Wednesday
    lo, hi = ol.event_range("today", now=now)
    assert (lo, hi) == (datetime(2026, 12, 9), datetime(2026, 12, 10))
    lo, hi = ol.event_range("this_week", now=now)
    assert lo == datetime(2026, 12, 7) and hi == datetime(2026, 12, 14)
    lo, hi = ol.event_range("next_week", now=now)
    assert lo == datetime(2026, 12, 14)
    lo, hi = ol.event_range("custom", "2026-12-01", "2026-12-03")
    assert hi == datetime(2026, 12, 4)  # bare end date is inclusive
    with pytest.raises(ValueError):
        ol.event_range("custom")


def test_list_events_and_draft_invite(ctx, fake_calendar):
    r = execute_call(ctx, "outlook_list_events", {"range": "today"})
    assert r.ok, r.summary
    subjects = [e["subject"] for e in r.data["events"]]
    assert subjects == ["Standup", "Budget review"]  # far-future event filtered out
    ev = r.data["events"][1]
    assert ev["required"] == ["priya@x.com", "ravi@x.com"] and ev["location"] == "Room 4" and ev["organizer"] == "Boss"
    assert FakeCalItems.last_filter.startswith("[Start] < '") and " AM'" in FakeCalItems.last_filter
    r = execute_call(ctx, "outlook_list_events", {"range": "today", "subject_contains": "budget"})
    assert [e["subject"] for e in r.data["events"]] == ["Budget review"]
    args = {"subject": "Q1 planning", "start": "2026-12-14T15:00", "duration_minutes": 45,
            "required": ["priya@x.com"], "optional": ["ravi@x.com"], "location": "Room 4", "body": "Agenda: budget"}
    assert classify_call(ctx, "c", "outlook_create_draft_invite", args).tier == 2
    r = execute_call(ctx, "outlook_create_draft_invite", args)
    assert r.ok and "not sent" in r.summary
    appt = fake_calendar.ns.items[r.data["entry_id"]]
    assert appt.saved and not appt.sent and appt.MeetingStatus == 1
    assert appt.Start == datetime(2026, 12, 14, 15, 0) and appt.End == datetime(2026, 12, 14, 15, 45)
    assert [(x.Address, x.Type) for x in appt.Recipients.items] == [("priya@x.com", 1), ("ravi@x.com", 2)]
    # sending the invite reuses outlook_send_draft → Tier 3 with attendee details
    c = classify_call(ctx, "s", "outlook_send_draft", {"entry_id": appt.EntryID})
    assert c.tier == 3
    from tools.base import describe_call

    d = describe_call(ctx, c)
    assert d["title"].startswith("SEND meeting invite") and d["details"]["attendees"] == "priya@x.com"
    # undo deletes the unsent invite
    ctx.backup.register_undo_handler("outlook_draft_created", ol.undo_draft)
    ctx.backup.undo(r.op_id)
    assert appt.deleted
    bad = execute_call(ctx, "outlook_create_draft_invite", {**args, "end": "2026-12-14T14:00"})
    assert not bad.ok


# ---------------------------------------------------------------------------
# Dynamic tool filtering
# ---------------------------------------------------------------------------
POOL = list(REGISTRY.values())


def _sel(text, files=(), prev=(), **kw):
    return select_tools(text, files, prev, specs=POOL, **kw)


@pytest.mark.parametrize("text,expected", [
    ("Create a memo in Word from the meeting notes and email it to Priya", {"files", "word", "outlook"}),
    ("make a 5 slide deck from sales.xlsx", {"files", "excel", "ppt"}),
    ("what's on my calendar this week?", {"files", "calendar"}),
    ("unzip backup.zip into a new folder", {"files", "archive"}),
    ("unzip invoices.zip", {"files", "archive", "pdf"}),
    ("Fill the NOC template for Ravi Kumar", {"files", "word"}),
    ("Extract invoice totals from these scanned PDFs, update my Excel tracker, and draft an Outlook email",
     {"files", "pdf", "excel", "outlook"}),
])
def test_tool_groups_by_keywords(text, expected):
    sel = _sel(text)
    assert sel.groups == expected, (sel.groups, sel.reasons)
    assert sel.est_tokens <= 3600


def test_tool_groups_by_attachment_and_previous_turn():
    sel = _sel("summarise this", files=["C:/w/brief.docx", "C:/w/q3.pptx", "C:/w/a.zip"])
    assert {"word", "ppt", "archive"} <= sel.groups and sel.reasons["word"] == "attached"
    sel = _sel("now send it to Priya", prev=["word"])
    assert {"word", "outlook"} <= sel.groups and sel.reasons["word"] == "previous"


def test_tool_groups_default_and_cloud():
    sel = _sel("hi, can you help me tidy things up?")
    assert sel.groups == {"files", "excel", "pdf", "word"}
    assert _sel("anything", all_groups=True).groups == {s.group for s in POOL}


def test_tool_budget_drops_least_relevant_but_never_core_or_attached():
    text = "Excel tracker, invoice pdf, word memo, slides deck, email it, calendar invite"
    sel = _sel(text, files=["x.pptx"], prev=["archive"], budget_tokens=2500)
    assert "files" in sel.groups and "ppt" in sel.groups  # core + attached kept
    assert sel.dropped[0] == "archive"  # carried-over groups go first
    assert sel.est_tokens <= 2500 or sel.groups == {"files", "ppt"}
    full = schema_tokens(POOL)
    assert full > 3600  # all tools would not fit — filtering is necessary


def test_unavailable_outlook_tools_never_offered():
    # off Windows the Outlook bridge is unavailable, so available_specs() hides mail/calendar tools
    sel = select_tools("email the calendar invite")
    from tools.base import available_specs

    offered = {s.name for s in available_specs(sel.groups)}
    if not ol.BRIDGE.available():
        assert not any(n.startswith("outlook_") for n in offered)


def test_system_prompt_hints_follow_groups():
    from agent.prompts import system_prompt

    s = system_prompt([{"path": "C:/w"}], [], False, "off", groups={"files", "word"})
    assert "word_fill_template" in s and "ppt_create" not in s
