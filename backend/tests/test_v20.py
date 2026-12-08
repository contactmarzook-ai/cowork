"""v2.0: plan → do → check, Deliverables panel, whole-task preview (SPEC §31)."""
from __future__ import annotations

import pytest

from core.errors import CoworkError, ValidationFailed

from agent import planning
from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse

MULTI = "Read budget.csv, then total it by region, then write the totals to totals.csv"
PLAN2 = "1. Read budget.csv | read | budget.csv\n2. Write the totals to totals.csv | create | totals.csv"


def script(container, *items):
    m = ScriptedChatModel(script=list(items), calls=[])
    container.agent.llm_override = lambda: m
    return m


def consume(gen):
    return parse_sse("".join(gen))


def checklists(ev):
    return [d for e, d in ev if e == "checklist"]


@pytest.fixture
def ws(workspace):
    (workspace / "budget.csv").write_text("Region,Amount\nNorth,10\nSouth,5\nNorth,7\n")
    return workspace


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text,multi", [
    ("what files do I have?", False),
    ("delete old.txt", False),
    (MULTI, True),
    ("1. clean the tracker\n2. email the summary to Priya", True),
    ("Clean the tracker, summarise totals by region and draft an email to the team with the chart", True),
    ('Run the playbook "X".\n\nSteps:\n1. a\n2. b', False),
    ("Compare v1 and v2 and then tell me", False),
])
def test_is_multi_step(text, multi):
    assert planning.is_multi_step(text) is multi


def test_parse_plan_and_checklist():
    steps = planning.parse_plan("Here is the plan:\n1. Read budget.csv | read | budget.csv\n"
                                "2) Overwrite budget.csv with clean rows | overwrite | budget.csv\n"
                                "3. Email the totals to Priya\n- bullet is ignored? no, bullets count | weird |")
    assert [s["effect"] for s in steps] == ["read", "overwrite", "email", "read"]
    assert steps[0]["target"] == "budget.csv"
    assert planning.parse_plan("SINGLE") == [] and planning.parse_plan("1. only one | read |") == []
    assert len(planning.parse_plan("\n".join(f"{i}. step {i}" for i in range(1, 12)))) == planning.MAX_STEPS
    cl = planning.make_checklist(["Inspect the workbook", "", "Delete the old copies", "Save a cleaned copy"])
    assert [s["id"] for s in cl] == ["s1", "s2", "s3"] and [s["effect"] for s in cl] == ["read", "delete", "create"]
    assert all(s["status"] == "pending" for s in cl)
    assert planning.needs_review(cl, "risky") and not planning.needs_review(cl, "off")
    safe = planning.make_checklist(["Read a", "Save b"])
    assert not planning.needs_review(safe, "risky") and planning.needs_review(safe, "always")
    assert planning.infer_effect("Send the minutes to the team") == "email"
    assert planning.infer_effect("Move the PDFs into Archive") == "move"


def test_check_file_and_check_step(tmp_path):
    from openpyxl import Workbook

    good = tmp_path / "t.xlsx"
    wb = Workbook()
    wb.active.append(["a", 1])
    wb.save(good)
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"not a zip")
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"hello")
    empty = tmp_path / "e.csv"
    empty.write_text("")
    assert planning.check_file(str(good)) is None
    assert "does not open" in planning.check_file(str(bad))
    assert "not a valid PDF" in planning.check_file(str(pdf))
    assert "is empty" in planning.check_file(str(empty))
    assert "was not created" in planning.check_file(str(tmp_path / "missing.docx"))
    ok = '{"ok": true, "summary": "Saved", "outputs": ["%s"]}' % good.as_posix()
    fail = '{"ok": false, "summary": "Path is outside the approved folders"}'
    assert planning.check_step([ok]) == ([], "checked: t.xlsx opens fine")
    assert planning.check_step([fail, ok])[0] == []  # fixed on the second try
    probs, _ = planning.check_step([ok, fail])
    assert probs and "last action failed" in probs[0]
    probs, _ = planning.check_step(['{"ok": true, "summary": "x", "outputs": ["%s"]}' % bad.as_posix()])
    assert "does not open" in probs[0]
    assert planning.check_step([]) == ([], "no files needed")
    assert planning.check_step(['{"ok": false, "summary": "User rejected this action"}']) == ([], "you rejected an action")
    assert planning.check_step(['{"ok": true, "summary": "long…[truncated'])[0] == []


# ---------------------------------------------------------------------------
# plan → do → check through the agent
# ---------------------------------------------------------------------------
def test_plan_do_check_runs_step_by_step(container, ws):
    model = script(container, PLAN2,
                   [("read_text_file", {"path": "budget.csv"})], "Read 3 rows.",
                   [("write_text_file", {"path": "totals.csv", "content": "Region,Total\nNorth,17\nSouth,5\n"})],
                   "Wrote totals.csv.",
                   "Done: totals.csv has North 17 and South 5.")
    agent = container.agent
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, MULTI))
    cl = checklists(ev)
    assert [s["title"] for s in cl[0]["steps"]] == ["Read budget.csv", "Write the totals to totals.csv"]
    assert cl[-1]["phase"] == "summary" and [s["status"] for s in cl[-1]["steps"]] == ["done", "done"]
    assert cl[-1]["steps"][1]["note"] == "checked: totals.csv opens fine"
    final = next(d for e, d in ev if e == "message.final")
    assert final["text"].startswith("Done: totals.csv") and final["outputs"][0].endswith("totals.csv")
    deltas = "".join(d["text"] for e, d in ev if e == "message.delta")
    assert "Read 3 rows" not in deltas and "Done: totals.csv" in deltas  # step lines are not streamed
    # short prompts per step: the first step call carries the step instruction
    first_step = model.calls[1][-1].content
    assert first_step.startswith("(Plan step 1 of 2: Read budget.csv — budget.csv)") and "Do only this step" in first_step
    assert "Plan step 2 of 2" in model.calls[3][-1].content and "Already done:\n1. Read budget.csv — done" in \
        model.calls[3][-1].content
    # the planner itself got no tools and the planning instructions
    assert "Break the user's request into a short checklist" in model.calls[0][0].content
    # the saved chat shows the user's message, the tool steps and the summary — not the internal step messages
    th = agent.get_thread(t)
    users = [m for m in th["messages"] if m["role"] == "user"]
    assert [u["content"] for u in users] == [MULTI]
    texts = [m["content"] for m in th["messages"] if m["role"] == "assistant" and m["content"]]
    assert texts == ["Done: totals.csv has North 17 and South 5."]
    assert [s["status"] for s in th["checklist"]] == ["done", "done"] and th["pending_plan"] is None
    # refresh / output origin uses the user's real request, not a step message
    assert agent.output_origin(str(ws / "totals.csv"))["display"] == MULTI


def test_failed_check_retries_then_passes(container, ws):
    script(container, PLAN2,
           [("read_text_file", {"path": "budget.csv"})], "Read.",
           [("write_text_file", {"path": "/elsewhere/totals.csv", "content": "x"})], "Wrote it.",  # fails
           [("write_text_file", {"path": "totals.csv", "content": "Region,Total\n"})], "Fixed: wrote totals.csv.",
           "All done.")
    t = container.agent.create_thread()["thread_id"]
    ev = consume(container.agent.stream_chat(t, MULTI))
    statuses = [[s["status"] for s in c["steps"]] for c in checklists(ev)]
    assert ["done", "retrying"] in statuses and statuses[-1] == ["done", "done"]
    retry = next(c for c in checklists(ev) if c["steps"][1]["status"] == "retrying")
    assert "last action failed" in retry["steps"][1]["note"]
    assert (ws / "totals.csv").exists()


def test_failed_twice_stops_and_asks(container, ws):
    plan3 = PLAN2 + "\n3. Email the totals to Priya | email | Priya"
    model = script(container, plan3, "OK",  # step 1: no tools
                   [("read_text_file", {"path": "nope.csv"})], "Tried.",
                   [("read_text_file", {"path": "nope2.csv"})], "Tried again.",
                   "I could not find the file. How should I continue?")
    container.settings.update({"agent": {"preview_plan": "off"}})
    t = container.agent.create_thread()["thread_id"]
    ev = consume(container.agent.stream_chat(t, MULTI))
    last = checklists(ev)[-1]
    assert [s["status"] for s in last["steps"]] == ["done", "failed", "skipped"] and last["phase"] == "summary"
    assert "could not be completed" in model.calls[-1][-1].content and "Do not call tools" in model.calls[-1][-1].content
    assert next(d for e, d in ev if e == "message.final")["text"].startswith("I could not find the file")


def test_whole_task_preview_run_edited_and_cancel(container, ws, monkeypatch):
    import tools.files as files_mod

    monkeypatch.setattr(files_mod, "send2trash", lambda p: __import__("os").remove(p))
    (ws / "old.txt").write_text("old")
    plan = ("1. Read budget.csv | read | budget.csv\n2. Delete old.txt | delete | old.txt\n"
            "3. Write totals.csv | create | totals.csv")
    script(container, plan,
           [("read_text_file", {"path": "budget.csv"})], "Read.",
           [("write_text_file", {"path": "totals.csv", "content": "a,b\n"})], "Wrote.",
           "Summary: totals.csv written; old.txt kept.")
    agent = container.agent
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, MULTI))
    assert [e for e, _ in ev][-2:] == ["plan.review", "run.paused"]
    review = ev[-2][1]
    assert review["risky"] == ["s2"] and [s["effect"] for s in review["steps"]] == ["read", "delete", "create"]
    assert not (ws / "totals.csv").exists(), "nothing runs before the plan is approved"
    assert agent.get_thread(t)["pending_plan"]["review_id"] == review["review_id"]
    with pytest.raises(CoworkError):
        consume(agent.stream_plan_decision(t, "ap_wrong", "run"))
    # drop the delete step and rename the last one
    ev2 = consume(agent.stream_plan_decision(t, review["review_id"], "run", [
        {"id": "s1", "title": "Read budget.csv"}, {"id": "s3", "title": "Write the region totals to totals.csv"}]))
    last = checklists(ev2)[-1]
    assert [s["title"] for s in last["steps"]] == ["Read budget.csv", "Write the region totals to totals.csv"]
    assert [s["status"] for s in last["steps"]] == ["done", "done"]
    assert (ws / "old.txt").exists() and (ws / "totals.csv").exists()
    assert next(d for e, d in ev2 if e == "message.final")["text"].startswith("Summary")
    # cancel: nothing runs
    script(container, plan)
    t2 = agent.create_thread()["thread_id"]
    rv = consume(agent.stream_chat(t2, MULTI))[-2][1]
    ev3 = consume(agent.stream_plan_decision(t2, rv["review_id"], "cancel"))
    assert next(d for e, d in ev3 if e == "message.final")["text"] == "OK — I did not run the plan. Nothing was changed."
    assert [s["status"] for s in agent.get_thread(t2)["checklist"]] == ["skipped"] * 3
    # a new message instead of answering drops the waiting plan
    script(container, plan, "Hello!")
    t3 = agent.create_thread()["thread_id"]
    consume(agent.stream_chat(t3, MULTI))
    script(container, "Hello!")
    ev4 = consume(agent.stream_chat(t3, "never mind, just say hello"))
    assert next(d for e, d in ev4 if e == "message.final")["text"] == "Hello!"
    assert agent.get_thread(t3)["pending_plan"] is None


def test_plan_modes_skill_steps_and_unattended(container, ws):
    agent = container.agent
    container.settings.update({"agent": {"plan_mode": "off"}})
    model = script(container, "Single loop answer.")
    t = agent.create_thread()["thread_id"]
    consume(agent.stream_chat(t, MULTI))
    assert len(model.calls) == 1 and not agent.get_thread(t)["checklist"]
    # skills: their own steps are the plan (no planner call); unattended runs never pause for a preview
    container.settings.update({"agent": {"plan_mode": "auto", "preview_plan": "always"}})
    model = script(container, [("read_text_file", {"path": "budget.csv"})], "Read.", "Checked.", "Summary of the run.")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, 'Run the playbook "Budget".', checklist=["Read budget.csv", "Check the totals"],
                                   auto_tier2=True, source="schedule"))
    assert "plan.review" not in [e for e, _ in ev]
    assert [s["title"] for s in checklists(ev)[0]["steps"]] == ["Read budget.csv", "Check the totals"]
    assert "Break the user's request" not in model.calls[0][0].content
    assert next(d for e, d in ev if e == "message.final")["text"] == "Summary of the run."
    # one-step skills keep the single loop
    model = script(container, "One step done.")
    t = agent.create_thread()["thread_id"]
    consume(agent.stream_chat(t, 'Run the playbook "One".', checklist=["Do it"]))
    assert len(model.calls) == 1
    # 'always' plans short chat messages too; a SINGLE reply falls back to the normal loop
    container.settings.update({"agent": {"plan_mode": "always"}})
    model = script(container, "SINGLE", "Hi there.")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "hello"))
    assert next(d for e, d in ev if e == "message.final")["text"] == "Hi there." and not checklists(ev)


def test_settings_validation_and_escalation(container):
    with pytest.raises(ValidationFailed):
        container.settings.update({"agent": {"plan_mode": "sometimes"}})
    with pytest.raises(ValidationFailed):
        container.settings.update({"agent": {"preview_plan": "never"}})
    agent = container.agent
    assert agent._escalation("t") is None  # off by default
    container.settings.update({"agent": {"escalate_to_cloud": True}})
    assert agent._escalation("t") is None  # no cloud key
    container.settings.set_api_key("openai", "sk-test") if hasattr(container.settings, "set_api_key") else None
    if container.settings.api_key("openai"):
        fn = agent._escalation("t")
        assert fn is not None
        from security.pii_guard import GuardedModel

        assert isinstance(fn(), GuardedModel)  # always through the privacy guard
        container.settings.update({"llm": {"mode": "cloud"}})
        assert agent._escalation("t") is None  # already online: nothing to escalate to


def test_escalated_retry_uses_cloud_model(container, ws):
    from langchain_core.messages import AIMessage

    local = script(container, PLAN2,
                   [("read_text_file", {"path": "budget.csv"})], "Read.",
                   [("write_text_file", {"path": "/x/t.csv", "content": "x"})], "Tried.",
                   [("write_text_file", {"path": "/x/t.csv", "content": "x"})], "Tried again.")
    cloud = ScriptedChatModel(script=[[("write_text_file", {"path": "totals.csv", "content": "a\n"})],
                                      "Cloud fixed it.", "Summary."], calls=[])
    orig = container.agent._deps

    def deps(*a, **kw):
        d = orig(*a, **kw)
        d.escalate = lambda: cloud
        return d

    container.agent._deps = deps
    t = container.agent.create_thread()["thread_id"]
    ev = consume(container.agent.stream_chat(t, MULTI))
    notes = [c["steps"][1]["note"] for c in checklists(ev) if c["steps"][1]["status"] == "retrying"]
    assert any("asking the online model" in n for n in notes)
    assert [s["status"] for s in checklists(ev)[-1]["steps"]] == ["done", "done"]
    assert len(cloud.calls) == 2 and (ws / "totals.csv").exists()
    assert isinstance(local.calls[-1][-1], object) and not isinstance(cloud.calls[0][-1], AIMessage)


# ---------------------------------------------------------------------------
# deliverables
# ---------------------------------------------------------------------------
def test_deliverables_list_compare_and_undo(client, ws):
    c = client.container
    (ws / "notes.txt").write_text("Line one\n\nLine two\n")
    c.settings.update({"agent": {"plan_mode": "off"}})
    script(c, [("write_text_file", {"path": "report.txt", "content": "Report v1"})], "Created report.txt.")
    t = c.agent.create_thread()["thread_id"]
    consume(c.agent.stream_chat(t, "write a report"))
    script(c, [("write_text_file", {"path": "notes.txt", "content": "Line one\n\nLine two changed\n"})], "Updated.")
    ev = consume(c.agent.stream_chat(t, "update notes.txt"))
    ap = next(d for e, d in ev if e == "approval.required")
    consume(c.agent.stream_approve(t, ap["approval_id"], "approve"))
    items = client.get(f"/api/chat/threads/{t}/deliverables").json()
    by = {i["name"]: i for i in items}
    assert by["report.txt"]["kind"] == "created" and by["report.txt"]["exists"] and by["report.txt"]["undoable"]
    assert by["report.txt"]["refreshable"] and by["notes.txt"]["refreshable"]
    assert by["notes.txt"]["kind"] == "changed" and by["notes.txt"]["comparable"]
    cmp = client.get("/api/deliverables/compare", params={"op_id": by["notes.txt"]["op_id"]}).json()
    assert cmp["kind"] == "docdiff" and cmp["counts"]["modified"] == 1
    assert cmp["old_path"].endswith("notes (before).txt")
    assert client.get("/api/deliverables/compare", params={"op_id": by["report.txt"]["op_id"]}).status_code == 404
    assert client.post(f"/api/history/{by['report.txt']['op_id']}/undo").status_code == 200
    again = {i["name"]: i for i in client.get(f"/api/chat/threads/{t}/deliverables").json()}
    assert again["report.txt"]["undone"] and not again["report.txt"]["exists"] and not again["report.txt"]["refreshable"]
    assert client.get("/api/chat/threads/nope/deliverables").status_code == 404


def test_plan_decision_api(client, ws):
    c = client.container
    script(c, "1. Read budget.csv | read |\n2. Delete budget.csv | delete | budget.csv")
    t = c.agent.create_thread()["thread_id"]
    rv = consume(c.agent.stream_chat(t, MULTI))[-2][1]
    r = client.post("/api/chat/plan-decision", json={"thread_id": t, "review_id": rv["review_id"], "decision": "run",
                                                     "steps": [{"id": "s1", "title": "  "}]})
    assert r.status_code in (400, 422)
    r = client.post("/api/chat/plan-decision", json={"thread_id": t, "review_id": rv["review_id"], "decision": "x"})
    assert r.status_code in (400, 422)
    r = client.post("/api/chat/plan-decision", json={"thread_id": t, "review_id": rv["review_id"], "decision": "cancel"})
    assert r.status_code == 200 and "run.completed" in r.text
    r = client.post("/api/chat/plan-decision", json={"thread_id": t, "review_id": rv["review_id"], "decision": "run"})
    assert r.status_code == 409
