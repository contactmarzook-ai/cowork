"""Deterministic Flows, HITL checkpoints and low-RAM unload (SPEC §27)."""
import json
import threading
import time

import pytest

from core import lowram
from core.errors import Conflict, ValidationFailed
from core.flows import FlowError, FlowStore, normalize, render
from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse


def consume(gen):
    return parse_sse("".join(gen))


def names(ev):
    return [e for e, _ in ev]


# ---- substitution & validation ------------------------------------------------
def test_render_inputs_and_steps_keep_types():
    res = {"s1": {"ok": True, "output": "C:/a/out.txt", "data": {"rows": 3, "sheets": ["A", "B"]}}}
    assert render("{{input.n}}", {"n": 5}, res) == 5
    assert render("{{ steps.s1.data.rows }}", {}, res) == 3
    assert render("{{steps.s1}}", {}, res) == "C:/a/out.txt"
    assert render({"p": "Total {{steps.s1.data.rows}} rows in {{input.f}}", "l": ["{{steps.s1.data.sheets.1}}"]},
                  {"f": "x.xlsx"}, res) == {"p": "Total 3 rows in x.xlsx", "l": ["B"]}
    with pytest.raises(FlowError):
        render("{{input.missing}}", {}, res)
    with pytest.raises(FlowError):
        render("{{steps.s1.nope}}", {}, res)
    assert render("{{steps.s9.output}}", {}, {}, dry=True) == "‹output of step s9›"


def test_normalize_rejects_bad_flows():
    tools = {"list_dir", "write_text_file"}
    with pytest.raises(ValidationFailed):
        normalize({"name": ""}, tools)
    with pytest.raises(ValidationFailed, match="unknown tool"):
        normalize({"name": "x", "steps": [{"tool": "format_disk"}]}, tools)
    with pytest.raises(ValidationFailed, match="no input"):
        normalize({"name": "x", "steps": [{"tool": "list_dir", "args": {"path": "{{input.dir}}"}}]}, tools)
    with pytest.raises(ValidationFailed, match="earlier steps"):
        normalize({"name": "x", "steps": [{"id": "a", "tool": "list_dir", "args": {"path": "{{steps.b.output}}"}},
                                          {"id": "b", "tool": "list_dir", "args": {}}]}, tools)
    f = normalize({"name": "x", "inputs": [{"name": "dir"}],
                   "steps": [{"tool": "list_dir", "args": {"path": "{{input.dir}}"}}, {"tool": "human_review"}]}, tools)
    assert [s["id"] for s in f["steps"]] == ["s1", "s2"]
    assert f["steps"][1]["require_approval"] is True and f["steps"][0]["require_approval"] is False


def test_store_crud(tmp_path):
    st = FlowStore(tmp_path / "flows", known_tools=lambda: ["list_dir"])
    f = st.save({"name": "Morning", "steps": [{"tool": "list_dir", "args": {"path": "."}}]})
    assert f["id"].startswith("fl_") and (tmp_path / "flows" / f"{f['id']}.json").is_file()
    f2 = st.save({**f, "name": "Morning check"}, f["id"])
    assert f2["created_at"] == f["created_at"] and st.list()[0]["name"] == "Morning check"
    st.delete(f["id"])
    assert st.list() == []


# ---- thread → flow → replay with zero LLM calls ---------------------------------
def test_thread_to_flow_replays_without_llm(client, workspace):
    c = client.container
    (workspace / "notes.txt").write_text("alpha")
    model = ScriptedChatModel(script=[[("read_text_file", {"path": "notes.txt"})],
                                      [("write_text_file", {"path": "copy.txt", "content": "alpha copy"})],
                                      "Done."], calls=[])
    c.agent.llm_override = lambda: model
    tid = c.agent.create_thread()["thread_id"]
    ev = consume(c.agent.stream_chat(tid, "copy my notes"))
    assert "run.completed" in names(ev)
    assert len(model.calls) == 3
    r = client.post(f"/api/flows/from-thread/{tid}", json={"name": "Copy notes"})
    assert r.status_code == 200, r.text
    flow = r.json()
    assert [s["tool"] for s in flow["steps"]] == ["read_text_file", "write_text_file"]
    (workspace / "copy.txt").unlink()

    # no model at all from here on: any LLM call would fail the test
    def boom():
        raise AssertionError("a flow without llm_prompt must not call the model")

    c.agent.llm_override = boom
    r = client.post(f"/api/flows/{flow['id']}/run", json={})
    ev = parse_sse(r.text)
    n = names(ev)
    assert n[0] == "run.started" and "plan" in n and n[-1] == "run.completed"
    assert ev[-1][1]["ok"] is True and ev[-1][1]["llm_calls"] == 0
    assert (workspace / "copy.txt").read_text() == "alpha copy"
    assert len(model.calls) == 3, "the model was not used again"
    # audit + undo still apply
    rows = c.db.query("SELECT tool, source FROM audit_log WHERE run_id=?", (ev[0][1]["run_id"],))
    assert {(r["tool"], r["source"]) for r in rows} == {("read_text_file", "flow"), ("write_text_file", "flow")}
    ops = c.db.query("SELECT tool FROM operations WHERE run_id=?", (ev[0][1]["run_id"],))
    assert any(o["tool"] == "write_text_file" for o in ops)


def test_inputs_and_step_references(client, workspace):
    (workspace / "in.txt").write_text("hello flows")
    body = {"name": "Echo", "inputs": [{"name": "src", "type": "path", "default": "in.txt"},
                                       {"name": "dest", "type": "text"}],
            "steps": [{"id": "read", "tool": "read_text_file", "args": {"path": "{{input.src}}"}},
                      {"id": "save", "tool": "write_text_file",
                       "args": {"path": "{{input.dest}}", "content": "Got: {{steps.read.summary}}"}}]}
    fid = client.post("/api/flows", json=body).json()["id"]
    r = client.post(f"/api/flows/{fid}/run", json={"inputs": {}})
    assert r.status_code in (400, 422) and "dest" in r.text
    ev = parse_sse(client.post(f"/api/flows/{fid}/run", json={"inputs": {"dest": "out.txt"}}).text)
    assert ev[-1][1]["ok"], ev
    assert (workspace / "out.txt").read_text().startswith("Got: ")


def test_dry_run_changes_nothing(client, workspace):
    body = {"name": "Dry", "steps": [{"tool": "write_text_file", "args": {"path": "x.txt", "content": "1"}},
                                     {"tool": "delete_path", "args": {"path": "x.txt"}}]}
    fid = client.post("/api/flows", json=body).json()["id"]
    ev = parse_sse(client.post(f"/api/flows/{fid}/run", json={"dry_run": True}).text)
    plan = next(d for e, d in ev if e == "plan")["steps"]
    assert [p["tier"] for p in plan] == [2, 3] and plan[1]["pause"] is True
    assert ev[-1][1]["dry_run"] and "approval.required" not in names(ev)
    assert not (workspace / "x.txt").exists()


def _run_async(c, fid, **kw):
    run_id, gen = c.flow_runner.stream(fid, kw.get("inputs"), kw.get("dry_run", False))
    events: list = []
    lock = threading.Event()

    def pump():
        for chunk in gen:
            events.extend(parse_sse(chunk))
        lock.set()

    threading.Thread(target=pump, daemon=True).start()
    return run_id, events, lock


def _wait_for(events, name, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        hit = [d for e, d in events if e == name]
        if hit:
            return hit[-1]
        time.sleep(0.02)
    raise AssertionError(f"no {name} in {[e for e, _ in events]}")


def test_require_approval_pauses_tier1_and_resumes(container, workspace):
    c = container
    (workspace / "a.txt").write_text("A")
    f = c.flows.save({"name": "Gate", "steps": [
        {"id": "look", "tool": "list_dir", "args": {"path": "."}, "require_approval": True},
        {"id": "w", "tool": "write_text_file", "args": {"path": "b.txt", "content": "B"}, "require_approval": True}]})
    run_id, events, done = _run_async(c, f["id"])
    ap = _wait_for(events, "approval.required")
    assert ap["tier"] == 1 and ap["step_id"] == "look" and ap["flow"] is True
    assert "tool.call" not in [e for e, _ in events], "nothing runs before approval"
    c.flow_runner.decide(run_id, ap["approval_id"], "approve")
    # second gate (Tier 2): edit the args, then continue
    t0 = time.time()
    while time.time() - t0 < 10 and sum(1 for e, _ in events if e == "approval.required") < 2:
        time.sleep(0.02)
    ap2 = [d for e, d in events if e == "approval.required"][1]
    assert ap2["step_id"] == "w" and ap2["tier"] == 2 and ap2["args"] == {"path": "b.txt", "content": "B"}
    with pytest.raises(Conflict):
        c.flow_runner.decide(run_id, "fap_stale", "approve")
    c.flow_runner.decide(run_id, ap2["approval_id"], "edit", {"path": "c.txt", "content": "edited"})
    assert done.wait(10)
    assert events[-1][1]["ok"] is True
    assert (workspace / "c.txt").read_text() == "edited" and not (workspace / "b.txt").exists()
    rows = c.db.query("SELECT tool, approval_status FROM audit_log WHERE run_id=? ORDER BY id", (run_id,))
    assert [(r["tool"], r["approval_status"]) for r in rows] == [("list_dir", "approved"),
                                                                 ("write_text_file", "edited")]


def test_tier3_always_pauses_and_stop_ends_run(container, workspace):
    c = container
    (workspace / "old.txt").write_text("bye")
    f = c.flows.save({"name": "Del", "steps": [{"tool": "delete_path", "args": {"path": "old.txt"}},
                                               {"tool": "list_dir", "args": {"path": "."}}]})
    run_id, events, done = _run_async(c, f["id"])
    ap = _wait_for(events, "approval.required")
    assert ap["tier"] == 3
    c.flow_runner.decide(run_id, ap["approval_id"], "stop")
    assert done.wait(10)
    assert events[-1][1].get("cancelled") and (workspace / "old.txt").exists()
    assert not any(e == "tool.call" for e, _ in events)


def test_human_review_and_failure_handling(container, workspace):
    c = container
    f = c.flows.save({"name": "Review", "steps": [
        {"tool": "human_review", "args": {"message": "Check the folder first"}},
        {"tool": "read_text_file", "args": {"path": "missing.txt"}, "continue_on_error": True},
        {"tool": "read_text_file", "args": {"path": "missing2.txt"}},
        {"tool": "list_dir", "args": {"path": "."}}]})
    run_id, events, done = _run_async(c, f["id"])
    ap = _wait_for(events, "approval.required")
    assert ap["review"] is True and ap["message"] == "Check the folder first"
    c.flow_runner.decide(run_id, ap["approval_id"], "approve")
    assert done.wait(10)
    end = events[-1][1]
    assert end["ok"] is False and end["failed_step"] == "s3"
    assert sum(1 for e, d in events if e == "tool.result" and not d["ok"]) == 2
    assert not any(e == "tool.call" and d["tool"] == "list_dir" for e, d in events)


def test_llm_prompt_step_is_the_only_model_use(container, workspace):
    c = container
    (workspace / "n.txt").write_text("q3 numbers")
    model = ScriptedChatModel(script=["A short summary."], calls=[])
    c.flow_runner.llm_factory = lambda: model
    f = c.flows.save({"name": "Sum", "steps": [
        {"id": "r", "tool": "read_text_file", "args": {"path": "n.txt"}},
        {"id": "ai", "tool": "llm_prompt", "args": {"prompt": "Summarise: {{steps.r.data}}"}},
        {"id": "w", "tool": "write_text_file", "args": {"path": "s.txt", "content": "{{steps.ai.text}}"}}]})
    run_id, events, done = _run_async(c, f["id"])
    assert done.wait(10)
    assert events[-1][1]["ok"] and events[-1][1]["llm_calls"] == 1
    assert "q3 numbers" in model.calls[0][0].content
    assert (workspace / "s.txt").read_text() == "A short summary."


def test_cancel_while_waiting(container, workspace):
    c = container
    f = c.flows.save({"name": "Wait", "steps": [{"tool": "human_review", "args": {}}]})
    run_id, events, done = _run_async(c, f["id"])
    _wait_for(events, "approval.required")
    assert c.flow_runner.cancel(run_id)
    assert done.wait(10) and events[-1][1].get("cancelled")


# ---- low RAM ----------------------------------------------------------------------
FAKE = __import__("pathlib").Path(__file__).with_name("fake_llama_server.py")


def test_idle_unload_stops_fake_llama_and_wakes(tmp_path, monkeypatch):
    from core.settings import Settings
    from llm import router
    from llm.llama_manager import LlamaManager

    monkeypatch.setenv("COWORK_LLAMA_BIN", str(FAKE))
    s = Settings(tmp_path / "appdata" / "config.json")
    (s.models_dir() / "tiny.gguf").write_bytes(b"GGUF" + b"\0" * 1024)
    llama = LlamaManager(s)
    llama.start()
    try:
        assert llama.state == "ready", llama.error
        proc = llama.proc
        assert llama.check_idle(time.time() + 60) is False  # not idle long enough
        with llama.use():
            assert llama.check_idle(time.time() + 3600) is False  # in use
        s.update({"llm": {"local": {"idle_unload_minutes": 0}}})
        assert llama.check_idle(time.time() + 3600) is False  # 0 = stay loaded
        s.update({"llm": {"local": {"idle_unload_minutes": 1}}})
        assert llama.check_idle(time.time() + 61) is True
        assert llama.state == "sleeping" and proc.poll() is not None and llama.proc is None
        ep = router.endpoint(s, llama)  # the next request wakes it
        assert llama.state == "ready" and ep["provider"] == "local" and llama.wakes == 1
        assert llama.proc is not None and llama.proc.poll() is None
    finally:
        llama.stop()


def test_settings_validate_idle_minutes(tmp_path):
    from core.settings import Settings

    s = Settings(tmp_path / "c.json")
    assert s.get("llm.local.idle_unload_minutes") == 5
    with pytest.raises(ValidationFailed):
        s.update({"llm": {"local": {"idle_unload_minutes": -1}}})
    s.update({"llm": {"local": {"idle_unload_minutes": "15"}}})
    assert s.get("llm.local.idle_unload_minutes") == 15


def test_chat_on_sleeping_model_emits_wake_status(container, workspace, monkeypatch):
    c = container
    c.llama.state = "sleeping"
    woke = []

    def wake():
        woke.append(1)
        c.llama.state = "mock"
        return True

    monkeypatch.setattr(c.llama, "wake", wake)
    tid = c.agent.create_thread()["thread_id"]
    ev = consume(c.agent.stream_chat(tid, "hello there"))
    assert ev[0][0] == "status" and "Waking up" in ev[0][1]["message"]
    assert woke and ev[-1][0] == "run.completed"


def test_flow_without_ai_never_wakes_model(container, workspace, monkeypatch):
    c = container
    c.llama.state = "sleeping"
    monkeypatch.setattr(c.llama, "wake", lambda: (_ for _ in ()).throw(AssertionError("woke")))
    f = c.flows.save({"name": "Pure", "steps": [{"tool": "list_dir", "args": {"path": "."}}]})
    run_id, events, done = _run_async(c, f["id"])
    assert done.wait(10) and events[-1][1]["ok"] and c.llama.state == "sleeping"


def test_lowram_releases_idle_resources():
    freed = []
    lowram.register("thing", lambda: freed.append(1) or True)
    lowram.touch("thing")
    assert lowram.sweep(time.time() + 10) == [] and "thing" in lowram.loaded()
    assert lowram.sweep(time.time() + lowram.RELEASE_AFTER_S + 1) == ["thing"]
    assert freed == [1] and "thing" not in lowram.loaded()


def test_ocr_and_whisper_register_release():
    import tools.audio as audio
    import tools.pdf_ocr as ocr

    ocr._ocr_engine = object()
    assert ocr.release_ocr() is True and ocr._ocr_engine is None
    audio._models["k"] = object()
    assert audio.release_whisper() is True and not audio._models


def test_flow_api_crud_and_tools(client):
    tools = client.get("/api/flows/tools").json()["items"]
    assert any(t["name"] == "list_dir" and t["tier"] == 1 and "path" in t["properties"] for t in tools)
    fid = client.post("/api/flows", json={"name": "A", "steps": [{"tool": "list_dir", "args": {}}]}).json()["id"]
    assert client.get("/api/flows").json()["items"][0]["id"] == fid
    r = client.put(f"/api/flows/{fid}", json={"name": "B", "steps": [{"tool": "nope"}]})
    assert r.status_code in (400, 422)
    assert client.put(f"/api/flows/{fid}", json={"name": "B", "steps": []}).json()["name"] == "B"
    assert client.delete(f"/api/flows/{fid}").status_code == 204
    assert client.get(f"/api/flows/{fid}").status_code == 404
    assert json.loads(client.post("/api/flows/runs/flow_x/decision",
                                  json={"approval_id": "a", "decision": "approve"}).text)["error"]


def test_save_as_flow_turns_folders_into_inputs(client, workspace, tmp_path):
    from core.flows import parameterize

    inputs, steps = parameterize([
        {"id": "s1", "tool": "list_dir", "args": {"path": "C:\\Data"}},
        {"id": "s2", "tool": "read_text_file", "args": {"path": "C:\\Data\\notes.txt"}},
        {"id": "s3", "tool": "x", "args": {"paths": ["/srv/in/a.pdf"], "content": "C:\\Data\\keep.txt", "path": "rel.txt"}}])
    assert inputs == [{"name": "folder", "type": "path", "default": "C:\\Data", "label": "Folder"},
                      {"name": "folder2", "type": "path", "default": "/srv/in", "label": "Folder 2"}]
    assert steps[0]["args"]["path"] == "{{input.folder}}" and steps[1]["args"]["path"] == "{{input.folder}}\\notes.txt"
    assert steps[2]["args"] == {"paths": ["{{input.folder2}}/a.pdf"], "content": "C:\\Data\\keep.txt", "path": "rel.txt"}
    # end to end: a chat with absolute paths → a flow that can be re-pointed at another approved folder
    c = client.container
    other = tmp_path / "other"
    other.mkdir()
    c.settings.add_workspace(str(other.resolve()), "other", "local")
    (workspace / "a.txt").write_text("A")
    (other / "a.txt").write_text("B")
    model = ScriptedChatModel(script=[[("read_text_file", {"path": str(workspace / "a.txt")})],
                                      [("write_text_file", {"path": str(workspace / "b.txt"), "content": "copy"})],
                                      "ok"], calls=[])
    c.agent.llm_override = lambda: model
    tid = c.agent.create_thread()["thread_id"]
    consume(c.agent.stream_chat(tid, "copy a"))
    flow = client.post(f"/api/flows/from-thread/{tid}").json()
    assert flow["inputs"][0]["name"] == "folder" and flow["inputs"][0]["default"] == str(workspace)
    ev = parse_sse(client.post(f"/api/flows/{flow['id']}/run", json={"inputs": {"folder": str(other)}}).text)
    assert ev[-1][1]["ok"], ev
    assert (other / "b.txt").read_text() == "copy"
