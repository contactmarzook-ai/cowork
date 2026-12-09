"""v2.2: projects, voice dictation, first-run experience (SPEC §33)."""
from __future__ import annotations

from pathlib import Path

import docx
import pytest
from openpyxl import load_workbook

from core.errors import CoworkError, NotFound, ValidationFailed
from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse


def script(container, *items):
    m = ScriptedChatModel(script=list(items), calls=[])
    container.agent.llm_override = lambda: m
    return m


def consume(gen):
    return parse_sse("".join(gen))


def system_text(model) -> str:
    return model.calls[-1][0].content


# ---------------------------------------------------------------------------
# projects
# ---------------------------------------------------------------------------
def test_project_crud_and_limits(container, workspace):
    store = container.projects
    (workspace / "style.docx").write_bytes(b"x")
    p = store.create("Q3 close", "Use INR and Indian number format.", files=["style.docx"])
    assert p["name"] == "Q3 close" and p["files"][0]["name"] == "style.docx" and p["files"][0]["exists"]
    assert p["limits"]["memory"] == 16000 and store.list()[0]["id"] == p["id"]
    p = store.update(p["id"], memory="- CFO is Anita", name="Q3 close 2026")
    assert p["memory"] == "- CFO is Anita" and p["name"] == "Q3 close 2026"
    for bad in ({"name": ""}, {"instructions": "x" * 4001}, {"memory": "x" * 16001}):
        with pytest.raises(ValidationFailed):
            store.update(p["id"], **bad)
    with pytest.raises(CoworkError):
        store.update(p["id"], files=["../outside.txt"])  # sandbox: only approved workspaces
    with pytest.raises(NotFound):
        store.get("prj_nope")


def test_project_chat_gets_instructions_memory_files_and_suggestion_tool(container, workspace):
    (workspace / "style.docx").write_bytes(b"x")
    p = container.projects.create("Q3 close", "Always answer in British English.", "- CFO is Anita",
                                  files=["style.docx"])
    t = container.agent.create_thread("x", p["id"])["thread_id"]
    m = script(container, [("suggest_memory", {"text": "Reports go to finance@acme.example every Monday"})],
               "Noted.")
    ev = consume(container.agent.stream_chat(t, "Send reports to finance every Monday from now on"))
    assert next(d for e, d in ev if e == "message.final")["text"] == "Noted."
    sys = system_text(m)
    assert "Project: Q3 close" in sys and "British English" in sys and "CFO is Anita" in sys
    assert str(workspace / "style.docx") in sys and "suggest_memory" in sys
    assert "project" in container.agent._last_kwargs(t)["tool_groups"]
    # the suggestion waits; nothing was saved
    assert container.projects.get(p["id"])["memory"] == "- CFO is Anita"
    sugs = container.agent.get_thread(t)["memory_suggestions"]
    assert [s["text"] for s in sugs] == ["Reports go to finance@acme.example every Monday"]
    assert container.projects.get(p["id"])["pending_suggestions"] == 1
    # the same suggestion again is not duplicated
    assert container.projects.suggest(t, "Reports go to finance@acme.example every  Monday")["id"] == sugs[0]["id"]
    # accept with an edit → appended to memory
    container.projects.decide(sugs[0]["id"], "accept", "Weekly reports go to finance every Monday")
    assert container.projects.get(p["id"])["memory"] == "- CFO is Anita\n- Weekly reports go to finance every Monday"
    assert container.agent.get_thread(t)["memory_suggestions"] == []
    with pytest.raises(ValidationFailed):
        container.projects.decide(sugs[0]["id"], "accept")
    # already remembered → duplicate, no new suggestion
    assert container.projects.suggest(t, "CFO is Anita")["status"] == "duplicate"


def test_chat_without_project_has_no_project_block(container):
    t = container.agent.create_thread("x")["thread_id"]
    m = script(container, "Hi.")
    consume(container.agent.stream_chat(t, "hello"))
    assert "Project:" not in system_text(m)
    assert "project" not in container.agent._last_kwargs(t)["tool_groups"]
    from tools.base import execute_call

    r = execute_call(_ctx(container, t), "suggest_memory", {"text": "x"})
    assert not r.ok and "not in a project" in r.summary


def _ctx(container, tid):
    from tools.base import ToolContext

    return ToolContext(sandbox=container.sandbox, backup=container.backup, settings=container.settings, thread_id=tid)


def test_projects_api_and_moving_chats(client, container):
    p = client.post("/api/projects", json={"name": "Hiring", "instructions": "Be brief."}).json()
    t = client.post("/api/chat/threads", json={"title": "x", "project_id": p["id"]}).json()
    assert t["project_id"] == p["id"]
    assert client.post("/api/chat/threads", json={"project_id": "prj_missing"}).status_code == 404
    rows = client.get("/api/chat/threads").json()
    assert rows[0]["project_id"] == p["id"] and client.get(f"/api/projects/{p['id']}").json()["chats"] == 1
    assert client.patch(f"/api/chat/threads/{t['thread_id']}", json={"project_id": ""}).json()["project_id"] is None
    client.patch(f"/api/chat/threads/{t['thread_id']}", json={"project_id": p["id"]})
    s = container.projects.suggest(t["thread_id"], "Interviews are on Tuesdays")
    assert client.get(f"/api/projects/{p['id']}/suggestions").json()[0]["id"] == s["id"]
    assert client.get(f"/api/chat/threads/{t['thread_id']}/memory-suggestions").json()[0]["id"] == s["id"]
    r = client.post(f"/api/memory-suggestions/{s['id']}", json={"decision": "dismiss"}).json()
    assert r["status"] == "dismissed" and client.get(f"/api/projects/{p['id']}").json()["memory"] == ""
    assert client.post(f"/api/memory-suggestions/{s['id']}", json={"decision": "maybe"}).status_code == 422
    audit = client.get("/api/audit", params={"tool": "project_memory"}).json()["items"]
    assert audit and "Dismissed" in audit[0]["summary"]
    assert client.patch(f"/api/projects/{p['id']}", json={"memory": "- a"}).json()["memory"] == "- a"
    assert client.delete(f"/api/projects/{p['id']}").status_code == 204
    assert client.get(f"/api/chat/threads/{t['thread_id']}").json()["project_id"] is None


# ---------------------------------------------------------------------------
# dictation
# ---------------------------------------------------------------------------
def test_dictation_transcribes_locally_and_deletes_audio(client, monkeypatch, tmp_path):
    from core.paths import data_dir
    from tools import audio

    seen = {}

    def fake(model_dir, path, language):
        seen.update(path=Path(path), exists=Path(path).exists(), suffix=Path(path).suffix, lang=language,
                    data=Path(path).read_bytes())
        return iter([(0.0, 1.0, " Summarise the"), (1.0, 2.0, " Q3 tracker  please. ")]), {"duration": 2.0,
                                                                                            "language": "en"}

    monkeypatch.setattr(audio, "TRANSCRIBER", fake)
    monkeypatch.setattr(audio, "engine_available", lambda: True)
    monkeypatch.setattr("llm.speech_models.active_speech_model", lambda s: tmp_path / "whisper-base.en")
    r = client.post("/api/dictation", content=b"OggS-fake-audio", headers={"Content-Type": "audio/webm;codecs=opus"})
    assert r.status_code == 200, r.text
    assert r.json()["text"] == "Summarise the Q3 tracker please." and r.json()["model"] == "whisper-base.en"
    assert seen["exists"] and seen["suffix"] == ".webm" and seen["data"] == b"OggS-fake-audio" and seen["lang"] is None
    assert not seen["path"].exists() and seen["path"].parent == data_dir() / "dictation"
    client.patch("/api/settings", json={"dictation": {"language": "en"}})
    client.post("/api/dictation", content=b"x", headers={"Content-Type": "audio/ogg"})
    assert seen["lang"] == "en" and seen["suffix"] == ".ogg"
    assert client.post("/api/dictation", content=b"").status_code == 422


def test_dictation_without_a_speech_model(client, monkeypatch):
    from tools import audio

    monkeypatch.setattr(audio, "engine_available", lambda: True)
    monkeypatch.setattr("llm.speech_models.active_speech_model", lambda s: None)
    r = client.post("/api/dictation", content=b"abc", headers={"Content-Type": "audio/webm"})
    assert r.status_code == 409 and "speech model" in r.json()["error"]["message"].lower()


# ---------------------------------------------------------------------------
# first run
# ---------------------------------------------------------------------------
def test_sample_workspace_and_guided_tasks(client, container, tmp_path):
    target = tmp_path / "Docs" / "Star Desk sample"
    st = client.get("/api/first-run").json()
    assert st["sample_path"] is None and len(st["first_tasks"]) == 3
    r = client.post("/api/onboarding/sample-workspace", json={"path": str(target)}).json()
    assert Path(r["path"]) == target.resolve()
    assert {"Sales Q3 2026.xlsx", "Team meeting notes.txt", "Supplier agreement.docx"} <= set(r["files"])
    assert any(Path(w["path"]) == target.resolve() for w in container.settings.workspaces())
    ws = load_workbook(target / "Sales Q3 2026.xlsx")["Sales"]
    values = [tuple(c.value for c in row) for row in ws.iter_rows(min_row=2)]
    assert len(values) == 20 and (None, None, None, None) in values
    assert len(values) != len(set(values)), "the sample has a duplicate row to clean"
    assert any(isinstance(v[3], str) for v in values), "and a number stored as text"
    assert "Liability" in "\n".join(p.text for p in docx.Document(str(target / "Supplier agreement.docx")).paragraphs)
    assert all(t["prompt"] and t["title"] for t in r["first_tasks"])
    # idempotent: files are not overwritten, the workspace is not added twice
    (target / "Team meeting notes.txt").write_text("mine", "utf-8")
    again = client.post("/api/onboarding/sample-workspace", json={"path": str(target)}).json()
    assert again["created"] == [] and (target / "Team meeting notes.txt").read_text("utf-8") == "mine"
    assert sum(Path(w["path"]) == target.resolve() for w in container.settings.workspaces()) == 1
    st = client.get("/api/first-run").json()
    assert st["sample_path"] == str(target.resolve()) and not st["has_chats"] and not st["dismissed"]
    client.post("/api/first-run/dismiss")
    assert client.get("/api/first-run").json()["dismissed"]


def test_default_sample_location(monkeypatch, tmp_path):
    from core import first_run

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert first_run.default_location() == tmp_path / "Star Desk sample"
    (tmp_path / "Documents").mkdir()
    assert first_run.default_location() == tmp_path / "Documents" / "Star Desk sample"
