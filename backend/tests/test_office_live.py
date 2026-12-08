"""v1.3 Live Office Companion (SPEC §18) — against a mocked GetActiveObject (devtools.fake_office)."""
from pathlib import Path

import pytest

from devtools import fake_office as fo
from tools import office_live as ol
from tools.base import classify_call, execute_call, load_all_tools

load_all_tools()


@pytest.fixture
def desk(tmp_path):
    folder = tmp_path / "docs"
    folder.mkdir()
    apps = fo.demo_desktop(folder)
    old = ol.BRIDGE
    ol.set_bridge(ol.OfficeBridge(get_active=fo.make_get_active(apps), foreground=lambda: "excel"))
    yield apps
    ol.set_bridge(old)


@pytest.fixture
def no_office():
    old = ol.BRIDGE
    ol.set_bridge(ol.OfficeBridge(get_active=fo.make_get_active({}), foreground=lambda: None))
    yield
    ol.set_bridge(old)


# ---------------------------------------------------------------------------
# detection
# ---------------------------------------------------------------------------
def test_active_context_detects_all_apps(desk):
    info = ol.active_context()
    assert info["available"] and info["primary"] == "excel"
    assert info["label"] == "Q3_Tracker.xlsx (Sheet1)"
    xl = info["apps"]["excel"]
    assert xl["title"] == "Q3_Tracker.xlsx" and xl["sheet"] == "Sheet1" and xl["selection"] == "A2:E5"
    assert info["apps"]["powerpoint"]["slide"] == 4 and info["apps"]["powerpoint"]["slides"] == 4
    assert info["apps"]["word"]["title"] == "Board_Memo.docx"
    assert info["apps"]["outlook"]["compose"] is True


def test_primary_follows_foreground_and_partial_apps(tmp_path):
    apps = fo.demo_desktop(tmp_path)
    apps["Excel.Application"] = None
    old = ol.BRIDGE
    try:
        ol.set_bridge(ol.OfficeBridge(get_active=fo.make_get_active(apps), foreground=lambda: "powerpoint"))
        info = ol.active_context()
        assert "excel" not in info["apps"] and info["primary"] == "powerpoint"
        assert info["label"] == "PitchDeck.pptx (Slide 4)"
        ol.set_bridge(ol.OfficeBridge(get_active=fo.make_get_active(apps), foreground=lambda: None))
        assert ol.active_context()["primary"] in ("powerpoint", "word", "outlook")
    finally:
        ol.set_bridge(old)


def test_no_office_open(ctx, no_office):
    info = ol.active_context()
    assert info["available"] and info["apps"] == {} and info["primary"] is None
    r = execute_call(ctx, "office_get_active_context", {})
    assert not r.ok and "No Office app is open" in r.summary
    r = execute_call(ctx, "excel_live_inspect", {})
    assert not r.ok and "Excel isn't open" in r.summary
    r = execute_call(ctx, "excel_live_edit", {"operations": [{"op": "write", "range": "A1", "values": [[1]]}]})
    assert not r.ok and "isn't open" in r.summary
    # classification must not crash when Excel is closed
    assert classify_call(ctx, "c", "excel_live_edit",
                         {"operations": [{"op": "write", "range": "A1", "values": [[1]]}]}).tier == 2


def test_unsupported_platform_reports_cleanly(ctx, monkeypatch):
    old = ol.BRIDGE
    try:
        ol.set_bridge(ol.OfficeBridge())
        monkeypatch.setattr(ol, "IS_WINDOWS", False)
        assert ol.active_context()["available"] is False
        assert not ol.BRIDGE.supported()
    finally:
        ol.set_bridge(old)


def test_get_active_context_tool(ctx, desk):
    r = execute_call(ctx, "office_get_active_context", {})
    assert r.ok and "Excel: Q3_Tracker.xlsx (Sheet1)" in r.summary and "Email: RE: Q3 numbers" in r.summary


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------
def test_excel_inspect(ctx, desk):
    r = execute_call(ctx, "excel_live_inspect", {})
    assert r.ok, r.summary
    d = r.data
    assert d["header"] == ["Region", "Owner", "Target", "Actual", "Status"] and len(d["preview"]) == 4
    assert d["used_range"] == "A1:E5" and d["selection"] == "A2:E5" and d["selection_values"][0][0] == "North"
    assert d["formula_cells"] == [] and r.preview


def test_excel_edit_tiers_formula_overwrite_is_tier3(ctx, desk):
    ws = desk["Excel.Application"].ActiveWorkbook.Worksheets("Sheet1")
    write = {"operations": [{"op": "write", "range": "F1", "values": [["Gap"]]}]}
    assert classify_call(ctx, "c", "excel_live_edit", write).tier == 2
    ws.Range("F2").Formula = "=C2-D2"
    over = {"operations": [{"op": "write", "range": "E2", "values": [["x", "y"]]}]}  # E2:F2 hits F2's formula
    c = classify_call(ctx, "c", "excel_live_edit", over)
    assert c.tier == 3 and c.risk == "overwrite"
    assert classify_call(ctx, "c", "excel_live_edit",
                         {"operations": [{"op": "formula", "range": "F2:F5", "formula": "=C2-D2"}]}).tier == 3
    assert classify_call(ctx, "c", "excel_live_edit", {"operations": [{"op": "clear", "range": "A5:E5"}]}).tier == 3
    assert classify_call(ctx, "c", "excel_live_edit", {"operations": [{"op": "autofit"}]}).tier == 2


def test_excel_edit_applies_ops_snapshots_and_undo(ctx, desk, tmp_path):
    xl = desk["Excel.Application"]
    ws = xl.ActiveWorkbook.Worksheets("Sheet1")
    r = execute_call(ctx, "excel_live_edit", {"operations": [
        {"op": "write", "range": "F1", "values": [["Gap"]]},
        {"op": "formula", "range": "F2:F5", "formula": "C2-D2"},
        {"op": "highlight_rows", "column": "Status", "equals": "Overdue", "fill": "red"},
        {"op": "format", "range": "A1:F1", "bold": True, "fill": "#1F4E79", "font_color": "white"},
        {"op": "format", "range": "C2:D5", "number_format": "#,##0"},
        {"op": "total_row", "columns": ["Target", "Actual"]},
        {"op": "autofit"},
        {"op": "add_sheet", "name": "Summary", "values": [["Metric", "Value"], ["Regions", 4]]},
        {"op": "highlight_rows", "column": "Nope"},
    ]})
    assert r.ok, r.summary
    assert ws.cells[(2, 6)] == "=C2-D2" and ws.cells[(5, 6)] == "=C5-D5"  # filled relatively
    assert ws.value(4, 6) == 52000
    assert ws.fmt[(4, 1)]["interior.Color"] == ol.bgr("red") and (2, 1) not in ws.fmt
    assert ws.fmt[(1, 1)]["font.Bold"] is True and ws.fmt[(1, 1)]["interior.Color"] == 0x794E1F
    assert ws.cells[(6, 1)] == "Total" and ws.cells[(6, 3)] == "=SUM(C2:C5)" and ws.value(6, 4) == 1106250
    assert ws.autofit
    assert [s.Name for s in xl.ActiveWorkbook.Worksheets.items] == ["Sheet1", "Summary"]
    assert any("skipped highlight_rows" in c for c in r.data["changes"])
    assert "Ctrl+Z won't revert" in r.summary and r.preview
    # never saved
    assert xl.ActiveWorkbook.saved_count == 0 and xl.ActiveWorkbook.Saved is False
    # snapshot is the pre-edit state; undo restores it as a NEW file next to the original
    snap = Path(r.data["snapshot"])
    assert snap.exists() and snap.parent.name == "live_snapshots"
    import openpyxl

    assert openpyxl.load_workbook(snap)["Sheet1"]["F1"].value is None
    ctx.backup.register_undo_handler("office_live_snapshot", ol.undo_snapshot)
    ctx.backup.undo(r.op_id)
    restored = tmp_path / "docs" / "Q3_Tracker (before Star Desk).xlsx"
    assert restored.exists(), list((tmp_path / "docs").iterdir())
    assert openpyxl.load_workbook(restored)["Sheet1"]["A2"].value == "North"


def test_excel_clear_and_sheet_selection(ctx, desk):
    ws = desk["Excel.Application"].ActiveWorkbook.Worksheets("Sheet1")
    r = execute_call(ctx, "excel_live_edit", {"operations": [{"op": "clear", "range": "A5:E5"}]})
    assert r.ok and (5, 1) not in ws.cells
    r = execute_call(ctx, "excel_live_inspect", {"sheet": "Missing"})
    assert not r.ok and "no sheet named" in r.summary


def test_excel_no_workbook(ctx, tmp_path):
    old = ol.BRIDGE
    try:
        ol.set_bridge(ol.OfficeBridge(get_active=fo.make_get_active({"Excel.Application": fo.FakeExcel(None)})))
        info = ol.active_context()
        assert info["label"] == "Excel (nothing open)"
        r = execute_call(ctx, "excel_live_inspect", {})
        assert not r.ok and "no workbook" in r.summary
    finally:
        ol.set_bridge(old)


def test_bgr_and_ranges():
    assert ol.bgr("#FF0000") == 0x0000FF and ol.bgr("blue") == 0xF7EBDD
    with pytest.raises(ValueError):
        ol.bgr("mauve-ish")
    assert ol.parse_range("Sheet1!$B$2:D5") == (2, 2, 5, 4) and ol.a1(2, 2, 5, 4) == "B2:D5"
    assert ol.col_letters(28) == "AB" and ol.col_num("AB") == 28


# ---------------------------------------------------------------------------
# PowerPoint
# ---------------------------------------------------------------------------
def test_ppt_inspect_and_edit(ctx, desk):
    pres = desk["PowerPoint.Application"].ActivePresentation
    r = execute_call(ctx, "ppt_live_inspect", {})
    assert r.ok and r.data["slide"]["title"] == "Regional numbers" and len(r.data["outline"]) == 4
    assert [b["text"] for b in r.data["slide"]["bullets"]][:2] == ["North 90%", "South 97%"]
    c = classify_call(ctx, "c", "ppt_live_edit", {"operations": [{"op": "set_title", "text": "x"}]})
    assert c.tier == 2
    r = execute_call(ctx, "ppt_live_edit", {"slide": 2, "operations": [
        {"op": "set_title", "text": "Q3 highlights"},
        {"op": "append_bullets", "bullets": ["Collections up 12%", {"text": "East lagging", "level": 1}]},
        {"op": "set_notes", "text": "Mention the East plan."},
        {"op": "tidy", "font": "Calibri", "size": 20},
    ]})
    assert r.ok, r.summary
    s2 = pres.slides[1]
    assert s2.Shapes.Item(1).TextFrame.TextRange.Text == "Q3 highlights"
    body = s2.Shapes.Item(2).TextFrame.TextRange
    assert body.paras[-1] == ("East lagging", 1) and body.paras[0] == ("Invoices cleared", 0)
    assert r.data["slide"]["notes"] == "Mention the East plan."
    assert body.Font.Name == "Calibri" and body.Font.Size == 20
    assert Path(r.data["snapshot"]).suffix == ".pptx" and pres.saved_count == 0
    # add a slide after the current one
    r = execute_call(ctx, "ppt_live_edit", {"operations": [
        {"op": "add_slide", "title": "Appendix", "bullets": ["Data sources"]}]})
    assert r.ok and len(pres.slides) == 5 and pres.slides[4].Shapes.Item(1).TextFrame.TextRange.Text == "Appendix"
    assert r.data["slide"]["index"] == 5
    r = execute_call(ctx, "ppt_live_inspect", {"slide": 9})
    assert not r.ok and "doesn't exist" in r.summary


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------
def test_word_inspect_and_insert(ctx, desk):
    wd = desk["Word.Application"]
    doc = wd.ActiveDocument
    r = execute_call(ctx, "word_live_inspect", {})
    assert r.ok and r.data["cursor_paragraph"] == 3 and r.data["around"][0] == "Board memo"
    r = execute_call(ctx, "word_live_edit", {"operations": [
        {"op": "insert_text", "text": "## Risks\n- East region **74%** of target\n- Hiring freeze"},
        {"op": "insert_table", "at": "end", "columns": ["Region", "Actual"], "rows": [["East", 148000]]},
    ]})
    assert r.ok, r.summary
    assert "Risks\rEast region 74% of target\rHiring freeze\rNext steps\r" in doc.text
    heading_at = doc.text.index("Risks")
    assert doc.style_at(heading_at) == -3 and doc.style_at(doc.text.index("Hiring")) == -49
    bold_at = doc.text.index("74%")
    assert (bold_at, bold_at + 3) in doc.bold
    assert len(doc.tables) == 1 and doc.tables[0].cells[(2, 1)].Text == "East"
    assert "Ctrl+Z" in r.summary and doc.saved_count == 0
    # replace selection
    start = doc.text.index("Summary of the quarter.")
    wd._start, wd._end = start, start + len("Summary of the quarter.")
    r = execute_call(ctx, "word_live_edit", {"operations": [{"op": "replace_selection", "text": "A strong quarter."}]})
    assert r.ok and "A strong quarter." in doc.text and "Summary of the quarter." not in doc.text


# ---------------------------------------------------------------------------
# Outlook compose & save
# ---------------------------------------------------------------------------
def test_outlook_compose(ctx, desk):
    item = desk["Outlook.Application"].ActiveInspector().CurrentItem
    assert classify_call(ctx, "c", "outlook_live_compose", {"insert_text": "Hi"}).tier == 2
    assert classify_call(ctx, "c", "outlook_live_compose", {"replace_body": "Hi"}).tier == 3
    r = execute_call(ctx, "outlook_live_compose", {"insert_text": "Totals attached.", "add_cc": ["cfo@example.com"]})
    assert r.ok and item.Body.startswith("Totals attached.") and item.Recipients.items[0].Type == 2
    assert item.sent is False
    desk["Outlook.Application"]._compose = None
    r = execute_call(ctx, "outlook_live_compose", {"insert_text": "x"})
    assert not r.ok and "No email is being written" in r.summary


def test_save_is_tier3_and_only_saves_when_called(ctx, desk):
    for app in ("excel", "powerpoint", "word"):
        c = classify_call(ctx, "c", "office_live_save", {"app": app})
        assert c.tier == 3
    r = execute_call(ctx, "office_live_save", {"app": "excel"})
    assert r.ok and desk["Excel.Application"].ActiveWorkbook.saved_count == 1


def test_save_unsaved_file_refused(ctx, tmp_path):
    apps = fo.demo_desktop(None)  # no folder → never saved
    old = ol.BRIDGE
    try:
        ol.set_bridge(ol.OfficeBridge(get_active=fo.make_get_active(apps)))
        r = execute_call(ctx, "office_live_save", {"app": "word"})
        assert not r.ok and "never been saved" in r.summary
    finally:
        ol.set_bridge(old)


def test_com_timeout_is_reported(ctx, desk):
    import threading

    gate = threading.Event()
    with pytest.raises(ol.OfficeNotOpen, match="did not respond"):
        ol.BRIDGE.call(lambda: gate.wait(2), timeout=0.2)
    gate.set()


def test_prune_snapshots(tmp_path):
    import os
    import time

    d = ol.snapshot_dir()
    old, new = d / "old.xlsx", d / "new.xlsx"
    old.write_text("x")
    new.write_text("y")
    os.utime(old, (time.time() - 40 * 86400,) * 2)
    assert ol.prune_snapshots() == 1 and new.exists() and not old.exists()


# ---------------------------------------------------------------------------
# routing & API
# ---------------------------------------------------------------------------
def test_live_context_prefers_live_tools(desk):
    from agent.graph import select_tools

    sel = select_tools("add a total row and highlight overdue rows", live={"app": "excel"}, budget_tokens=10 ** 6)
    assert {"office_live", "excel_live"} <= sel.groups and "excel" not in sel.groups
    # an attached workbook keeps the disk tools too
    sel = select_tools("merge this into the sheet", ["C:/x/other.xlsx"], live={"app": "excel"}, budget_tokens=10 ** 6)
    assert {"excel", "excel_live"} <= sel.groups
    sel = select_tools("tidy this slide", live={"app": "powerpoint"}, budget_tokens=10 ** 6)
    assert "ppt_live" in sel.groups and "ppt" not in sel.groups
    # without a UI context, "the open workbook" in the text still routes to live tools
    sel = select_tools("in my open workbook, bold the header row of the sheet", budget_tokens=10 ** 6)
    assert {"office_live", "excel_live", "excel"} <= sel.groups
    sel = select_tools("summarise invoices.pdf", budget_tokens=10 ** 6)
    assert not any(g.endswith("_live") for g in sel.groups)
    # live groups survive a tight budget
    sel = select_tools("highlight rows in the tracker spreadsheet and draft an email", live={"app": "excel"},
                       budget_tokens=900)
    assert {"office_live", "excel_live"} <= sel.groups


def test_mcp_routing_groups():
    from agent.graph import select_tools
    from tools.base import ToolSpec

    def fake(name, group):
        return ToolSpec(name=name, description="d", args_model=ol.ContextArgs, func=lambda c, a: None, tier=3,
                        risk="external", group=group)

    pool = [fake("list_dir", "files"), fake("mcp_jira__search", "mcp:jira"), fake("mcp_git__log", "mcp:git")]
    routing = [{"group": "mcp:jira", "words": ["jira", "ticket"], "always": False},
               {"group": "mcp:git", "words": ["git"], "always": True}]
    sel = select_tools("open a jira ticket for this", specs=pool, routing=routing)
    assert sel.groups == {"files", "mcp:jira", "mcp:git"}
    sel = select_tools("hello", specs=pool, routing=routing)
    assert "mcp:jira" not in sel.groups and "mcp:git" in sel.groups


def test_office_active_api_and_chat_live_context(client, desk):
    r = client.get("/api/office/active")
    assert r.status_code == 200 and r.json()["label"] == "Q3_Tracker.xlsx (Sheet1)"
    from llm.mock import ScriptedChatModel

    llm = ScriptedChatModel(script=["Done."], calls=[], bound=[])
    client.container.agent.llm_override = lambda: llm
    r = client.post("/api/chat/stream", json={"message": "add a total row",
                                              "live_office_context": {"app": "excel", "label": "Q3_Tracker.xlsx (Sheet1)",
                                                                      "selection": "A2:E5", "junk": {"x": 1}}})
    assert r.status_code == 200
    offered = llm.bound[-1] if llm.bound else []
    assert "excel_live_edit" in offered and "excel_transform" not in offered
    tid = r.headers["X-Thread-Id"]
    msgs = client.get(f"/api/chat/threads/{tid}").json()
    assert msgs


def test_office_active_api_without_office(client, no_office):
    r = client.get("/api/office/active").json()
    assert r["apps"] == {} and r["primary"] is None
