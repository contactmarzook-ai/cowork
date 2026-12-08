"""v1.1 Sub-phase B: skills / playbooks (SPEC §15.7) and workspace memory (§15.8)."""
import json

import pytest

from agent.graph import select_tools
from core.errors import Conflict, NotFound, ValidationFailed
from core.memory import INJECT_LIMIT, MemoryStore
from core.skills import BUILTIN_DIR, SkillStore, draft_from_thread, parse_skill, render, to_text
from tests.conftest import parse_sse
from tools.base import load_all_tools

BUILTINS = {"invoice-pdfs-to-excel", "meeting-notes-to-actions", "folder-cleanup-monthly", "excel-clean-and-summary",
            "weekly-status-deck", "meeting-recording-to-minutes"}
SIMPLE = "---\nname: Quick totals\ndescription: Sum a sheet\ntriggers: [quick totals]\nsteps:\n  - Inspect {{file}}\n" \
         "  - Total it\ninputs:\n  - name: file\n    prompt: Which file\n---\nBe brief.\n"


# ---------------------------------------------------------------------------
# skills: parsing & rendering
# ---------------------------------------------------------------------------
def test_builtins_parse_and_render():
    ids = {p.stem for p in BUILTIN_DIR.glob("*.md")}
    assert ids == BUILTINS
    for sid in ids:
        sk = parse_skill(sid, (BUILTIN_DIR / f"{sid}.md").read_text(encoding="utf-8"))
        assert sk.name and sk.description and 3 <= len(sk.steps) <= 30 and sk.triggers
        values = {i["name"]: "X" for i in sk.inputs}
        msg = render(sk, values)
        assert msg.startswith(f'Run the playbook "{sk.name}"') and "1. " in msg and "{{" not in msg


def test_builtin_steps_route_to_the_right_tools():
    def groups(sid, **vals):
        sk = parse_skill(sid, (BUILTIN_DIR / f"{sid}.md").read_text(encoding="utf-8"))
        return select_tools(render(sk, vals), budget_tokens=10 ** 6, specs=list(load_all_tools().values())).groups

    assert {"pdf", "excel"} <= groups("invoice-pdfs-to-excel")
    assert {"word", "outlook"} <= groups("meeting-notes-to-actions", notes="n.docx", recipients="a@b.c")
    assert {"excel", "pdf"} <= groups("excel-clean-and-summary", file="x.xlsx")
    assert "ppt" in groups("weekly-status-deck", folder="P", week="W50")


def test_parse_errors_are_readable():
    for text, msg in [("no front matter", "front matter"), ("---\nname: [\n---\n", "valid YAML"),
                      ("---\ndescription: x\nsteps: [a]\n---\n", "'name' is required"),
                      ("---\nname: x\n---\n", "at least one step"),
                      ("---\nname: x\nsteps: [a]\ninputs: [{prompt: p}]\n---\n", "needs a 'name'"),
                      ("---\nname: x\nsteps: {a: 1}\n---\n", "list of text")]:
        with pytest.raises(ValidationFailed, match=msg):
            parse_skill("t", text)


def test_render_inputs_defaults_and_missing():
    sk = parse_skill("q", SIMPLE)
    with pytest.raises(ValidationFailed, match="Which file"):
        render(sk, {})
    msg = render(sk, {"file": "sales.xlsx"})
    assert "- Which file: sales.xlsx" in msg and "1. Inspect sales.xlsx" in msg and "Guidance:\nBe brief." in msg
    t = to_text("Round trip", "d", ["one", "two: with colon"], triggers=["rt"])
    assert parse_skill("rt", t).steps == ["one", "two: with colon"]


# ---------------------------------------------------------------------------
# skills: store
# ---------------------------------------------------------------------------
def test_store_installs_builtins_once_and_respects_edits_and_deletes(tmp_path):
    st = SkillStore(tmp_path / "skills")
    assert set(st.install_builtins()) == BUILTINS
    assert {s["id"] for s in st.list()} == BUILTINS and all(s["builtin"] and not s["modified"] for s in st.list())
    # edit one, delete another → a later start must not undo either
    text = st.get("weekly-status-deck")["text"].replace("Weekly Status Deck", "My Status Deck")
    st.update("weekly-status-deck", text)
    st.delete("folder-cleanup-monthly")
    assert st.install_builtins() == []
    ids = {s["id"]: s for s in st.list()}
    assert "folder-cleanup-monthly" not in ids
    assert ids["weekly-status-deck"]["modified"] and ids["weekly-status-deck"]["name"].startswith("My Status")
    # restore default
    st.reset("weekly-status-deck")
    assert not st.get("weekly-status-deck")["modified"]
    st.reset("folder-cleanup-monthly")
    assert "folder-cleanup-monthly" in {s["id"] for s in st.list()}
    with pytest.raises(NotFound):
        st.reset("not-builtin")


def test_store_crud_and_invalid_files(tmp_path):
    st = SkillStore(tmp_path / "s", builtin_dir=tmp_path / "none")
    created = st.create(SIMPLE)
    assert created["id"] == "quick-totals" and created["text"] == SIMPLE and not created["builtin"]
    with pytest.raises(Conflict):
        st.create(SIMPLE)
    with pytest.raises(ValidationFailed):
        st.update("quick-totals", "broken")
    with pytest.raises(NotFound):
        st.get("../config")
    (tmp_path / "s" / "bad.md").write_text("oops", encoding="utf-8")
    bad = next(s for s in st.list() if s["id"] == "bad")
    assert "front matter" in bad["error"]
    with pytest.raises(ValidationFailed, match="has an error"):
        st.skill("bad")
    assert st.unique_id("quick-totals") == "quick-totals-2"


def test_draft_from_thread_keeps_successful_steps_in_order(tmp_path):
    st = SkillStore(tmp_path / "s", builtin_dir=tmp_path / "none")
    thread = {"title": "Invoices into tracker", "messages": [
        {"role": "user", "content": "Put the invoice totals into tracker.xlsx"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "name": "pdf_extract_text", "args": {"path": "C:/w/inv1.pdf"}},
            {"id": "b", "name": "excel_inspect", "args": {"path": "C:/w/missing.xlsx"}}]},
        {"role": "tool", "tool_call_id": "a", "content": json.dumps({"ok": True, "summary": "x"})},
        {"role": "tool", "tool_call_id": "b", "content": json.dumps({"ok": False, "summary": "not found"})},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c", "name": "excel_write_table", "args": {"path": "C:/w/tracker.xlsx", "columns": ["A"], "rows": []}},
            {"id": "d", "name": "delete_files", "args": {"paths": ["C:/w/old.txt"]}}]},
        {"role": "tool", "tool_call_id": "c", "content": json.dumps({"ok": True, "summary": "ok"})},
        {"role": "tool", "tool_call_id": "d", "content": json.dumps({"ok": False, "summary": "User rejected this action"})},
        {"role": "assistant", "content": "Done"}]}
    d = draft_from_thread(thread, st)
    sk = parse_skill(d["id"], d["text"])
    assert d["id"] == "invoices-into-tracker" and sk.name == "Invoices into tracker"
    assert len(sk.steps) == 2 and "inv1.pdf" in sk.steps[0] and "tracker.xlsx" in sk.steps[1]
    assert sk.description == "Put the invoice totals into tracker.xlsx"
    with pytest.raises(ValidationFailed, match="no successful steps"):
        draft_from_thread({"messages": [{"role": "user", "content": "hi"}]}, st)


# ---------------------------------------------------------------------------
# memory
# ---------------------------------------------------------------------------
def test_memory_put_get_cap_and_injection(tmp_path):
    m = MemoryStore(tmp_path / "mem")
    ws = [{"path": str(tmp_path / "A"), "label": "Finance"}, {"path": str(tmp_path / "B"), "label": "HR"}]
    assert m.get(ws[0]["path"])["text"] == "" and m.prompt_notes(ws) == ""
    r = m.put(ws[0]["path"], "Sign emails as Priya.\r\nAmounts in INR.")
    assert r["text"] == "Sign emails as Priya.\nAmounts in INR.\n" and r["bytes"] == len(r["text"])
    raw = m.path_for(ws[0]["path"]).read_text(encoding="utf-8")
    assert raw.startswith(f"<!-- workspace: {ws[0]['path']} -->")
    notes = m.prompt_notes(ws)
    assert notes == "[Finance]\nSign emails as Priya.\nAmounts in INR."
    # cap: 1 KB total, cut at a line boundary
    m.put(ws[1]["path"], "\n".join(f"Rule {i}: " + "x" * 60 for i in range(40)))
    notes = m.prompt_notes(ws)
    assert len(notes.encode("utf-8")) <= INJECT_LIMIT and notes.endswith("… (notes truncated)")
    assert all(line.startswith(("[", "Sign", "Amounts", "Rule", "…")) and (not line.startswith("Rule") or line.endswith("x"))
               for line in notes.split("\n"))
    with pytest.raises(ValidationFailed, match="4 KB"):
        m.put(ws[0]["path"], "y" * 5000)
    m.put(ws[0]["path"], "   ")  # empty → cleared
    assert not m.path_for(ws[0]["path"]).exists()


def test_notes_reach_the_system_prompt():
    from agent.prompts import system_prompt

    s = system_prompt([{"path": "C:/w"}], [], False, "off", notes="[w]\nUse DD-MM-YYYY dates.")
    assert "Workspace notes (from the user" in s and "Use DD-MM-YYYY dates." in s
    assert "Workspace notes" not in system_prompt([{"path": "C:/w"}], [], False, "off", notes="")


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def test_skills_api_crud_run_and_save_from_thread(client, workspace):
    from llm.mock import ScriptedChatModel

    skills = client.get("/api/skills").json()
    assert BUILTINS <= {s["id"] for s in skills}
    assert client.get("/api/skills/invoice-pdfs-to-excel").json()["text"].startswith("---")
    r = client.post("/api/skills", json={"text": SIMPLE})
    assert r.status_code == 200 and r.json()["id"] == "quick-totals"
    assert client.post("/api/skills", json={"text": SIMPLE}).status_code == 409
    assert client.put("/api/skills/quick-totals", json={"text": "nope"}).status_code == 422
    # run: missing input → 422; then a real run on its own thread
    assert client.post("/api/skills/quick-totals/run", json={}).status_code == 422
    (workspace / "a.txt").write_text("hello")
    llm = ScriptedChatModel(script=[[("list_dir", {"path": str(workspace)})], "Listed."], calls=[], bound=[])
    client.container.agent.llm_override = lambda: llm
    r = client.post("/api/skills/quick-totals/run", json={"inputs": {"file": "sales.xlsx"}})
    assert r.status_code == 200
    events = parse_sse(r.text)
    assert ("run.completed" in [e for e, _ in events]), events
    tid = r.headers["X-Thread-Id"]
    first_prompt = llm.calls[0][-1].content
    assert 'Run the playbook "Quick totals"' in first_prompt and "1. Inspect sales.xlsx" in first_prompt
    t = client.get(f"/api/chat/threads/{tid}").json()
    assert t["messages"][0]["content"] == "▶ Quick totals" and t["title"] == "▶ Quick totals"
    # save that run as a skill (draft) and store it
    d = client.post(f"/api/skills/from-thread/{tid}").json()
    assert "List" in d["text"] or "list" in d["text"]
    drafted = parse_skill(d["id"], d["text"])
    assert drafted.name == "Quick totals (from chat)" and d["id"] == "quick-totals-from-chat"
    saved = client.post("/api/skills", json={"text": d["text"], "id": d["id"]})
    assert saved.status_code == 200, saved.text
    assert client.delete(f"/api/skills/{d['id']}").status_code == 204
    assert client.post("/api/skills/quick-totals/reset").status_code == 404
    assert client.post("/api/skills/weekly-status-deck/reset").status_code == 200


def test_memory_api_and_prompt(client, workspace):
    from llm.mock import ScriptedChatModel

    ws_id = client.get("/api/workspaces").json()[0]["id"]
    assert client.get(f"/api/memory/{ws_id}").json()["text"] == ""
    r = client.put(f"/api/memory/{ws_id}", json={"text": "Vendor ACME = ACME Supplies Pvt Ltd"})
    assert r.status_code == 200 and r.json()["injected_bytes_limit"] == 1024
    llm = ScriptedChatModel(script=["ok"], calls=[], bound=[])
    client.container.agent.llm_override = lambda: llm
    client.post("/api/chat/stream", json={"message": "hello"})
    assert "Vendor ACME = ACME Supplies Pvt Ltd" in llm.calls[0][0].content
    assert client.put(f"/api/memory/{ws_id}", json={"text": "z" * 5000}).status_code == 422
    assert client.delete(f"/api/memory/{ws_id}").status_code == 204
    assert client.get("/api/memory/nope").status_code == 404
