"""v1.8: hot folders, document diff & redline, role packs, refreshable outputs (SPEC §23)."""
from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path

import pytest

from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse
from tools.base import classify_call, execute_call


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def make_docx(path: Path, paras: list[str]) -> Path:
    import docx

    d = docx.Document()
    for t in paras:
        if t.startswith("#"):
            d.add_heading(t[1:].strip(), 1)
        else:
            d.add_paragraph(t)
    d.save(path)
    return path


OLD = ["#Payment", "1.1 Payment is due within 30 days of invoice.", "1.2 Late payments incur interest of 1% per month.",
       "#Termination", "2.1 Either party may terminate with 60 days written notice.",
       "2.2 Confidentiality survives termination."]
NEW = ["#Payment", "1.1 Payment is due within 45 days of invoice.",
       "#Termination", "2.1 Either party may terminate with 60 days written notice.",
       "2.2 Confidentiality survives termination for 3 years.", "2.3 The supplier must return all data within 10 days."]


def _script(container, *items):
    m = ScriptedChatModel(script=list(items), calls=[])
    container.agent.llm_override = lambda: m
    return m


SKILL = """---
name: File intake
description: Log a new file
inputs:
  - name: file
    prompt: The new file
  - name: sheet
    prompt: Tracker sheet
    default: Inbox
steps:
  - Read "{{file}}" and note it in {{sheet}}.
---
"""


# ---------------------------------------------------------------------------
# 1. hot folders
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name,ignored", [
    ("~$Contract.docx", True), (".~lock.sheet.xlsx#", True), ("report.tmp", True), ("video.mp4.part", True),
    ("big.zip.crdownload", True), ("desktop.ini", True), ("Thumbs.db", True), (".hidden.pdf", True),
    ("notes.docx~", True), ("invoice.pdf", False), ("Q3 Report.xlsx", False),
])
def test_ignored_names(name, ignored):
    from core.hot_folders import is_ignored

    assert is_ignored(Path("C:/w/In") / name) is ignored
    assert is_ignored(Path("C:/w/.cowork_history/x/invoice.pdf"))


def test_pattern_matching(tmp_path):
    from core.hot_folders import matches, recursive

    f = tmp_path / "In"
    assert matches(f, f / "a.PDF", "*.pdf") and not matches(f, f / "a.docx", "*.pdf")
    assert matches(f, f / "a.docx", "*.pdf; *.docx")
    assert not matches(f, f / "sub" / "a.pdf", "*.pdf") and matches(f, f / "sub" / "a.pdf", "**/*.pdf")
    assert not matches(f, tmp_path / "Other" / "a.pdf", "*")
    assert recursive("**/*.pdf") and not recursive("*.pdf;*.docx")


@pytest.fixture
def hot(container, workspace):
    container.skills.create(SKILL, "file-intake")
    inbox = workspace / "Inbox"
    inbox.mkdir()
    return container.hot, inbox


def _rule(hot_mgr, inbox, **kw):
    return hot_mgr.create({"name": "Intake", "folder_path": str(inbox), "glob_pattern": "*.pdf",
                           "skill_id": "file-intake", "debounce_seconds": 3, **kw})


def test_hot_folder_validation(hot, tmp_path):
    mgr, inbox = hot
    from core.errors import ValidationFailed

    with pytest.raises(ValidationFailed, match="approved workspace"):
        outside = tmp_path / "outside"
        outside.mkdir()
        _rule(mgr, outside)
    with pytest.raises(ValidationFailed, match="skill"):
        _rule(mgr, inbox, skill_id="")
    with pytest.raises(ValidationFailed, match="between 1 and 300"):
        _rule(mgr, inbox, debounce_seconds=0)
    r = _rule(mgr, inbox)
    assert r["workspace_id"] and r["enabled"] and r["glob_pattern"] == "*.pdf" and r["exists"]
    r = mgr.update(r["id"], {"enabled": False, "debounce_seconds": 5})
    assert not r["enabled"] and r["debounce_seconds"] == 5
    mgr.delete(r["id"])
    assert mgr.list() == []


def test_debounce_lock_and_single_trigger(hot):
    mgr, inbox = hot
    rule = _rule(mgr, inbox)
    started: list = []
    mgr._start = lambda rule, path: started.append(Path(path).name)
    locked = {"on": True}
    mgr.lock_check = lambda p: locked["on"]
    f = inbox / "inv1.pdf"
    f.write_bytes(b"%PDF-1.4 part")
    assert mgr.feed(rule, str(f), now=0)
    assert not mgr.feed(rule, str(inbox / "~$inv1.pdf"), now=0)  # lock file ignored
    assert not mgr.feed(rule, str(inbox / "inv1.docx"), now=0)  # pattern mismatch
    mgr.feed(rule, str(f), now=2)  # a second event restarts the timer
    assert mgr.process_due(now=4) == [] and started == []  # 2 + 3 s not reached yet
    assert mgr.process_due(now=5.1) == []  # due, but locked → waits
    f.write_bytes(b"%PDF-1.4 complete file")
    locked["on"] = False
    assert mgr.process_due(now=20) == []  # unlocked now, but the size changed since the last check
    assert [Path(p).name for _, p in mgr.process_due(now=30)] == ["inv1.pdf"] and started == ["inv1.pdf"]
    # the same file again (e.g. a duplicate event) does not trigger twice
    mgr.feed(rule, str(f), now=31)
    mgr.process_due(now=40)
    mgr.process_due(now=50)
    assert started == ["inv1.pdf"]


def test_paused_disabled_and_vanished(hot, container):
    mgr, inbox = hot
    rule = _rule(mgr, inbox)
    mgr._start = lambda rule, path: pytest.fail("should not run")
    mgr.lock_check = lambda p: False
    container.settings.update({"scheduler": {"paused": True}})
    assert not mgr.feed(rule, str(inbox / "a.pdf"), now=0)
    container.settings.update({"scheduler": {"paused": False}})
    assert not mgr.feed({**rule, "enabled": False}, str(inbox / "a.pdf"), now=0)
    mgr.feed(rule, str(inbox / "gone.pdf"), now=0)  # never written / deleted again
    assert mgr.process_due(now=100) == [] and mgr.pending == {}


def test_hot_folder_end_to_end_with_watchdog(hot, container):
    mgr, inbox = hot
    model = _script(container, "Logged inv7.pdf in Inbox.")
    rule = _rule(mgr, inbox, debounce_seconds=1)
    mgr.start()
    try:
        time.sleep(0.5)
        (inbox / "~$draft.pdf").write_bytes(b"lock")
        (inbox / "inv7.pdf").write_bytes(b"%PDF-1.4 hello")
        for _ in range(100):
            r = mgr.get(rule["id"])
            if r["last_status"] and r["last_status"] != "running":
                break
            time.sleep(0.1)
    finally:
        mgr.stop()
    assert r["last_status"] == "ok", r
    assert r["last_file"].endswith("inv7.pdf") and r["last_thread_id"]
    sent = "\n".join(str(m.content) for m in model.calls[0])
    assert "The new file: " in sent and "inv7.pdf" in sent and "Tracker sheet: Inbox" in sent
    thread = container.agent.get_thread(r["last_thread_id"])
    assert thread["title"].startswith("📂 Intake: inv7.pdf") and thread["source"] == "hot_folder"
    note = container.notify.since(0)[-1]
    assert note["kind"] == "done" and "processed inv7.pdf" in note["title"]
    assert len(model.calls) == 1  # the lock file never triggered a run


def test_hot_folder_tier3_pauses_and_notifies(hot, container, workspace):
    mgr, inbox = hot
    (workspace / "old.txt").write_text("x")
    _script(container, [("delete_path", {"path": "old.txt"})])
    rule = _rule(mgr, inbox)
    f = inbox / "x.pdf"
    f.write_bytes(b"%PDF")
    out = mgr.run(rule["id"], str(f))
    assert out["status"] == "needs_approval" and (workspace / "old.txt").exists()
    assert container.notify.since(0)[-1]["kind"] == "approval"
    assert mgr.get(rule["id"])["last_status"] == "needs_approval"


def test_hot_folder_api(client, workspace):
    client.container.skills.create(SKILL, "file-intake")
    (workspace / "Drop").mkdir()
    r = client.post("/api/hot-folders", json={"name": "Drop", "folder_path": str(workspace / "Drop"),
                                              "skill_id": "file-intake"})
    assert r.status_code == 200, r.text
    hid = r.json()["id"]
    assert client.get("/api/hot-folders").json()[0]["glob_pattern"] == "*"
    assert client.patch(f"/api/hot-folders/{hid}", json={"glob_pattern": "*.xlsx"}).json()["glob_pattern"] == "*.xlsx"
    assert client.get("/api/schedules/state").json()["has_enabled"] is True  # keeps the tray app running
    assert client.post("/api/hot-folders", json={"name": "x", "folder_path": "/nope", "skill_id": "file-intake"}
                       ).status_code == 422
    assert client.delete(f"/api/hot-folders/{hid}").status_code == 204
    assert client.get("/api/hot-folders").json() == []


# ---------------------------------------------------------------------------
# 2. document diff & redline
# ---------------------------------------------------------------------------
def test_compare_docx_changes_and_sections(ctx, workspace):
    old = make_docx(workspace / "v1.docx", OLD)
    new = make_docx(workspace / "v2.docx", NEW)
    assert classify_call(ctx, "c", "compare_documents", {"old_path": str(old), "new_path": str(new)}).tier == 1
    r = execute_call(ctx, "compare_documents", {"old_path": str(old), "new_path": str(new)})
    assert r.ok, r.summary
    assert r.data["counts"] == {"added": 1, "deleted": 1, "modified": 2, "unchanged": 3}
    ch = {(c["type"], c["section"]) for c in r.data["changes"]}
    assert ch == {("modified", "Payment › 1.1"), ("deleted", "Payment › 1.2"), ("modified", "Termination › 2.2"),
                  ("added", "Termination › 2.3")}
    assert all(c["type"] != "equal" for c in r.data["changes"])  # only changed clauses go to the model
    pv = r.preview
    assert pv["kind"] == "docdiff" and pv["counts"]["modified"] == 2
    mod = next(row for row in pv["rows"] if row["type"] == "modified")
    assert ["30", True] in mod["old_parts"] and ["45", True] in mod["new_parts"]
    # deterministic: same input → same output
    r2 = execute_call(ctx, "compare_documents", {"old_path": str(old), "new_path": str(new)})
    assert r2.data == r.data


def test_identical_documents(ctx, workspace):
    a = make_docx(workspace / "a.docx", OLD)
    b = make_docx(workspace / "b.docx", OLD)
    r = execute_call(ctx, "compare_documents", {"old_path": str(a), "new_path": str(b)})
    assert r.ok and "same text" in r.summary and r.data["changes"] == []


def test_redline_docx_runs_and_tiers(ctx, workspace):
    import docx

    old = make_docx(workspace / "v1.docx", OLD)
    new = make_docx(workspace / "v2.docx", NEW)
    out = workspace / "redline.docx"
    args = {"old_path": str(old), "new_path": str(new), "output_path": str(out)}
    assert classify_call(ctx, "c", "compare_documents", args).tier == 2
    r = execute_call(ctx, "compare_documents", args)
    assert r.ok and r.outputs == [str(out)] and r.op_id
    d = docx.Document(str(out))
    runs = [(run.text, bool(run.font.strike), bool(run.font.underline),
             str(run.font.color.rgb) if run.font.color and run.font.color.type else None)
            for p in d.paragraphs for run in p.runs]
    assert ("30", True, False, "C00000") in runs and ("45", False, True, "0A7F3F") in runs
    assert ("1.2 Late payments incur interest of 1% per month.", True, False, "C00000") in runs
    assert ("2.3 The supplier must return all data within 10 days.", False, True, "0A7F3F") in runs
    assert ("2.1 Either party may terminate with 60 days written notice.", False, False, None) in runs  # context kept
    assert classify_call(ctx, "c", "compare_documents", args).tier == 3  # now it would overwrite
    ctx.backup.undo(r.op_id)
    assert not out.exists()


def test_variance_xlsx(ctx, workspace):
    import openpyxl

    old = make_docx(workspace / "v1.docx", OLD)
    new = make_docx(workspace / "v2.docx", NEW)
    out = workspace / "changes.xlsx"
    r = execute_call(ctx, "compare_documents", {"old_path": str(old), "new_path": str(new), "output_path": str(out)})
    assert r.ok
    ws = openpyxl.load_workbook(out).active
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0] == ("Clause / Section", "Change Type", "Old Text", "New Text")
    assert sorted(r[1] for r in rows[1:]) == ["Added", "Deleted", "Modified", "Modified"]
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref
    bad = execute_call(ctx, "compare_documents", {"old_path": str(old), "new_path": str(new),
                                                  "output_path": str(workspace / "x.csv")})
    assert not bad.ok and ".xlsx" in bad.summary


def test_compare_pdf_pair(ctx, workspace):
    from reportlab.pdfgen import canvas

    def pdf(path, paras):
        c = canvas.Canvas(str(path))
        c.setFont("Helvetica", 10)
        y = 770
        for t in paras:
            c.drawString(72, y, t)
            y -= 28
        c.save()
        return path

    a = pdf(workspace / "a.pdf", ["1. Rent is 50,000 per month.", "2. Deposit is three months.", "3. Lock-in 12 months."])
    b = pdf(workspace / "b.pdf", ["1. Rent is 55,000 per month.", "2. Deposit is three months."])
    r = execute_call(ctx, "compare_documents", {"old_path": str(a), "new_path": str(b)})
    assert r.ok, r.summary
    assert r.data["counts"]["modified"] == 1 and r.data["counts"]["deleted"] == 1
    assert any("55,000" in c["new"] for c in r.data["changes"])


def test_diff_tool_selection():
    from agent.graph import select_tools
    from tools.base import REGISTRY

    for text in ("compare contract_v1.docx with contract_v2.docx", "what changed between the two policies?",
                 "make a redline of the NDA versions"):
        sel = select_tools(text, specs=list(REGISTRY.values()))
        assert "diff" in sel.groups and sel.est_tokens <= 3600, (text, sel.groups)


# ---------------------------------------------------------------------------
# 3. role packs
# ---------------------------------------------------------------------------
def _zip(path: Path, entries: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for n, d in entries.items():
            zf.writestr(n, d)
    return path


MANIFEST = json.dumps({"name": "Finance Ops", "role": "Accounts", "version": "1.0.0",
                       "star_desk_min_version": "1.8.0"})


def test_pack_export_import_roundtrip(client, workspace, tmp_path):
    c = client.container
    c.skills.create(SKILL, "file-intake")
    tpl = make_docx(tmp_path / "letterhead.docx", ["Acme letterhead"])
    c.settings.update({"brand": {"word_template_path": str(tpl)}})
    ws_id = c.settings.workspaces()[0]["id"]
    c.memory.put(str(workspace), "Amounts in INR. Sign as Finance.")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    r = client.post("/api/packs/export", json={"name": "Finance Ops", "role": "Accounts", "version": "1.2.0",
                                               "skill_ids": ["file-intake", "invoice-pdfs-to-excel"],
                                               "include_brand_templates": True, "memory_workspace_id": ws_id,
                                               "output_dir": str(out_dir)})
    assert r.status_code == 200, r.text
    pack = Path(r.json()["path"])
    assert pack.name == "finance-ops-1.2.0.stardesk-pack"
    names = set(zipfile.ZipFile(pack).namelist())
    assert names == {"manifest.json", "skills/file-intake.md", "skills/invoice-pdfs-to-excel.md",
                     "templates/letterhead.docx", "memory_template.md"}
    # import on a "fresh" install: preview first (writes nothing), then install
    c.skills.delete("file-intake")
    c.memory.put(str(workspace), "Existing note.")
    pv = client.post("/api/packs/import", json={"path": str(pack)}).json()
    assert pv["manifest"]["name"] == "Finance Ops" and pv["templates"] == ["letterhead.docx"]
    assert {s["id"]: s["exists"] for s in pv["skills"]} == {"file-intake": False, "invoice-pdfs-to-excel": True}
    assert "INR" in pv["memory_template"] and "file-intake" not in {s["id"] for s in c.skills.list()}
    res = client.post("/api/packs/import", json={"path": str(pack), "confirm": True, "apply_templates": True,
                                                 "memory_workspace_id": ws_id}).json()
    assert res["skills"] == ["file-intake", "invoice-pdfs-to-excel-2"]  # existing id kept, copy suffixed
    assert c.skills.get("file-intake")["name"] == "File intake"
    assert Path(c.settings.get("brand.word_template_path")).name == "letterhead.docx"
    assert "packs" in c.settings.get("brand.word_template_path")
    mem = c.memory.get(str(workspace))["text"]
    assert mem.startswith("Existing note.") and "From role pack: Finance Ops" in mem and "INR" in mem
    # overwrite instead of suffixing
    res = client.post("/api/packs/import", json={"path": str(pack), "confirm": True, "overwrite": True}).json()
    assert res["skills"] == ["file-intake", "invoice-pdfs-to-excel"]


@pytest.mark.parametrize("entry,msg", [
    ("../evil.md", "Unsafe path"), ("/etc/passwd", "Unsafe path"), ("C:/Windows/x.md", "Unsafe path"),
    ("skills\\..\\x.md", "Unsafe path"), ("templates/a:stream.docx", "Unsafe file name"),
    ("templates/CON.docx", "Unsafe file name"),
    ("skills/run.exe", "program or script"), ("tools/setup.ps1", "program or script"), ("x.bat", "program or script"),
    ("lib/helper.py", "program or script"), ("evil.dll", "program or script"), ("templates/macro.docm", "program"),
])
def test_pack_refuses_unsafe(client, tmp_path, entry, msg):
    pack = _zip(tmp_path / "bad.stardesk-pack", {"manifest.json": MANIFEST, entry: b"x"})
    r = client.post("/api/packs/import", json={"path": str(pack)})
    assert r.status_code == 422 and msg in r.json()["error"]["message"], r.text
    r = client.post("/api/packs/import", json={"path": str(pack), "confirm": True})
    assert r.status_code == 422


def test_pack_refuses_symlink_and_non_zip_and_newer_version(client, tmp_path):
    p = tmp_path / "link.stardesk-pack"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("manifest.json", MANIFEST)
        info = zipfile.ZipInfo("skills/link.md")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    assert "link" in client.post("/api/packs/import", json={"path": str(p)}).json()["error"]["message"]
    junk = tmp_path / "junk.stardesk-pack"
    junk.write_bytes(b"not a zip")
    assert client.post("/api/packs/import", json={"path": str(junk)}).status_code == 422
    future = _zip(tmp_path / "f.stardesk-pack", {"manifest.json": json.dumps({"name": "F", "star_desk_min_version": "9.0"})})
    assert "needs Star Desk 9.0" in client.post("/api/packs/import", json={"path": str(future)}).json()["error"]["message"]
    nomani = _zip(tmp_path / "n.stardesk-pack", {"skills/a.md": SKILL})
    assert "manifest" in client.post("/api/packs/import", json={"path": str(nomani)}).json()["error"]["message"]


def test_pack_ignores_extras_and_rejects_bad_skills(client, tmp_path):
    pack = _zip(tmp_path / "p.stardesk-pack", {"manifest.json": MANIFEST, "skills/ok-one.md": SKILL,
                                               "README.txt": "hi", "images/logo.png": b"\x89PNG"})
    pv = client.post("/api/packs/import", json={"path": str(pack)}).json()
    assert pv["ignored"] == ["README.txt", "images/logo.png"] and pv["skills"][0]["name"] == "File intake"
    bad = _zip(tmp_path / "b.stardesk-pack", {"manifest.json": MANIFEST, "skills/broken.md": "no front matter"})
    pv = client.post("/api/packs/import", json={"path": str(bad)}).json()
    assert pv["skills"][0]["error"]
    r = client.post("/api/packs/import", json={"path": str(bad), "confirm": True})
    assert r.status_code == 422 and "broken.md" in r.json()["error"]["message"]
    assert "broken" not in {s["id"] for s in client.container.skills.list()}  # nothing half-installed


def test_pack_export_validation(client):
    assert client.post("/api/packs/export", json={"name": "", "skill_ids": ["x"]}).status_code == 422
    assert client.post("/api/packs/export", json={"name": "P", "skill_ids": []}).status_code == 422
    assert client.post("/api/packs/export", json={"name": "P", "skill_ids": ["nope"]}).status_code == 404
    r = client.post("/api/packs/export", json={"name": "P", "skill_ids": ["weekly-status-deck"]})
    assert r.status_code == 200 and Path(r.json()["path"]).parent.name == "packs"


# ---------------------------------------------------------------------------
# 4. refreshable outputs
# ---------------------------------------------------------------------------
def test_output_origin_and_refresh(client, workspace):
    c = client.container
    out = workspace / "summary.docx"
    _script(c, [("word_create", {"output_path": str(out), "title": "Summary", "content": "v1"})], "Created it.")
    tid = c.agent.create_thread()["thread_id"]
    parse_sse("".join(c.agent.stream_chat(tid, "Summarize the folder into summary.docx")))
    assert out.exists()
    o = client.get("/api/outputs/origin", params={"path": str(out)}).json()
    assert o["thread_id"] == tid and o["display"] == "Summarize the folder into summary.docx"
    assert client.get("/api/outputs/origin", params={"path": str(workspace / "other.docx")}).status_code == 404
    # refresh: the same prompt again; replacing the file needs Tier 3 approval
    m = _script(c, [("word_create", {"output_path": str(out), "title": "Summary", "content": "v2"})])
    r = client.post("/api/outputs/refresh", json={"path": str(out)})
    assert r.headers["X-Thread-Id"] == tid
    ev = parse_sse(r.text)
    sent = "\n".join(str(x.content) for x in m.calls[0])
    assert "Summarize the folder into summary.docx" in sent and "Refresh: do this again" in sent
    assert "approval.required" in [e for e, _ in ev]
    th = c.agent.get_thread(tid)
    assert th["messages"][-3]["content"] == "↻ Refresh summary.docx" or any(
        mm["content"] == "↻ Refresh summary.docx" for mm in th["messages"])
    # the origin keeps the original prompt (a refresh of a refresh does not stack notes)
    approval = next(d for e, d in ev if e == "approval.required")
    _script(c, "Updated.")
    parse_sse("".join(c.agent.stream_approve(tid, approval["approval_id"], "approve")))
    origin = c.db.one("SELECT prompt, display FROM outputs WHERE thread_id=?", (tid,))
    assert origin["prompt"].count("Refresh:") == 0 and origin["display"] == "Summarize the folder into summary.docx"
