"""LangGraph agent: tier routing, interrupt_before on Tier 3, approve / reject / edit, cancel, recovery."""

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse


@pytest.fixture
def agent(container, workspace):
    return container.agent


def script(container, *items):
    m = ScriptedChatModel(script=list(items), calls=[])
    container.agent.llm_override = lambda: m
    return m


def consume(gen):
    return parse_sse("".join(gen))


def names(events):
    return [e for e, _ in events]


def test_tier1_runs_automatically(container, agent, workspace):
    (workspace / "a.txt").write_text("hello")
    model = script(container, [("list_dir", {"path": "."})], "You have one file: a.txt")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "what files do I have?"))
    n = names(ev)
    assert n[0] == "run.started" and "plan" in n and "approval.required" not in n
    call = next(d for e, d in ev if e == "tool.call")
    res = next(d for e, d in ev if e == "tool.result")
    assert call["tool"] == "list_dir" and call["tier"] == 1 and res["ok"] and res["preview"]["kind"] == "table"
    assert ev[-2][0] == "message.final" and "a.txt" in ev[-2][1]["text"]
    assert ev[-1][0] == "run.completed"
    # the model saw the tool result
    assert isinstance(model.calls[1][-1], ToolMessage) and "a.txt" in model.calls[1][-1].content
    seqs = [d["seq"] for _, d in ev]
    assert seqs == sorted(seqs)


def test_tier3_interrupts_then_approve_executes(container, agent, workspace, monkeypatch):
    import tools.files as files_mod

    trashed = []
    monkeypatch.setattr(files_mod, "send2trash", lambda p: (trashed.append(p), __import__("os").remove(p)))
    (workspace / "old.txt").write_text("bye")
    script(container, [("delete_path", {"path": "old.txt"})], "Deleted old.txt.")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "delete old.txt"))
    assert names(ev)[-2:] == ["approval.required", "run.paused"]
    ap = ev[-2][1]
    assert ap["tier"] == 3 and ap["actions"][0]["risk"] == "delete"
    assert "Recycle Bin" in ap["actions"][0]["title"]
    assert (workspace / "old.txt").exists(), "nothing may run before approval"
    th = agent.get_thread(t)
    assert th["pending_approval"]["approval_id"] == ap["approval_id"]

    from core.errors import Conflict

    with pytest.raises(Conflict):
        agent.stream_approve(t, "ap_wrong", "approve")
    ev2 = consume(agent.stream_approve(t, ap["approval_id"], "approve"))
    res = next(d for e, d in ev2 if e == "tool.result")
    assert res["ok"] and res["op_id"] and res["call_id"] == ap["actions"][0]["call_id"]
    assert not (workspace / "old.txt").exists() and trashed
    assert names(ev2)[-2:] == ["message.final", "run.completed"]
    assert agent.get_thread(t)["pending_approval"] is None
    # undo brings it back from .cowork_history
    container.backup.undo(res["op_id"])
    assert (workspace / "old.txt").read_text() == "bye"


def test_reject_tells_model_and_skips(container, agent, workspace):
    (workspace / "keep.txt").write_text("keep")
    model = script(container, [("delete_path", {"path": "keep.txt"})], "OK, I left it alone.")
    t = agent.create_thread()["thread_id"]
    ap = consume(agent.stream_chat(t, "delete keep.txt"))[-2][1]
    ev = consume(agent.stream_approve(t, ap["approval_id"], "reject", comment="I still need it"))
    assert (workspace / "keep.txt").exists()
    assert ("step.updated", "skipped") in [(e, d.get("status")) for e, d in ev]
    last_tool = model.calls[-1][-1]
    assert isinstance(last_tool, ToolMessage) and "rejected" in last_tool.content and "I still need it" in last_tool.content
    assert ev[-2][1]["text"] == "OK, I left it alone."


def test_edited_args_on_approve(container, agent, workspace):
    (workspace / "n.txt").write_text("v1")
    script(container, [("write_text_file", {"path": "n.txt", "content": "v2 by model"})], "Done")
    t = agent.create_thread()["thread_id"]
    ap = consume(agent.stream_chat(t, "overwrite n.txt"))[-2][1]
    action = ap["actions"][0]
    assert action["risk"] == "overwrite" and action["preview"]["kind"] == "diff"
    edited = {action["call_id"]: {"path": "n.txt", "content": "v2 edited by user"}}
    consume(agent.stream_approve(t, ap["approval_id"], "approve", edited_args=edited))
    assert (workspace / "n.txt").read_text() == "v2 edited by user"


def test_mixed_batch_gated_at_highest_tier(container, agent, workspace):
    (workspace / "x.txt").write_text("x")
    script(container, [("list_dir", {"path": "."}), ("delete_path", {"path": "x.txt"})], "ok")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "list then delete"))
    assert "tool.call" not in names(ev), "whole batch waits for approval"
    assert len(ev[-2][1]["actions"]) == 2


def test_tier2_gating_setting(container, agent, workspace):
    container.settings.update({"hitl": {"tier2_requires_approval": True}})
    script(container, [("write_text_file", {"path": "new.txt", "content": "hi"})], "ok")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "make a file"))
    assert ev[-2][0] == "approval.required" and ev[-2][1]["tier"] == 2
    assert not (workspace / "new.txt").exists()


def test_new_message_while_pending_auto_rejects(container, agent, workspace):
    (workspace / "a.txt").write_text("a")
    model = script(container, [("delete_path", {"path": "a.txt"})], "Sure, here's something else.")
    t = agent.create_thread()["thread_id"]
    consume(agent.stream_chat(t, "delete a.txt"))
    ev = consume(agent.stream_chat(t, "actually never mind, just say hi"))
    assert ev[-1][0] == "run.completed", ev
    assert (workspace / "a.txt").exists()
    msgs = model.calls[-1]
    assert any(isinstance(m, ToolMessage) and "new message" in m.content for m in msgs)
    # conversation stays valid: every tool call has a matching tool message
    th = agent.get_thread(t)
    ids = {c["id"] for m in th["messages"] if m["role"] == "assistant" for c in m["tool_calls"]}
    answered = {m["tool_call_id"] for m in th["messages"] if m["role"] == "tool"}
    assert ids == answered


def test_invalid_args_and_sandbox_errors_return_to_model(container, agent, tmp_path):
    script(container, [("read_text_file", {"path": str(tmp_path / "nope.txt")}),
                               ("excel_inspect", {})], "I couldn't do that.")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "read outside and inspect excel"))
    results = [d for e, d in ev if e == "tool.result"]
    assert len(results) == 2 and not any(r["ok"] for r in results)
    assert "Blocked" in results[0]["summary"] and "Invalid arguments" in results[1]["summary"]


def test_iteration_limit(container, agent, workspace):
    container.settings.update({"llm": {"max_tool_iterations": 2}})
    script(container, [("list_dir", {"path": "."})], [("list_dir", {"path": "."})], "Summary after limit")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "loop"))
    assert ev[-2][1]["text"] == "Summary after limit"


def test_text_tool_call_from_small_model(container, agent, workspace):
    (workspace / "z.txt").write_text("z")
    script(container, AIMessage(content='<tool_call>{"name": "list_dir", "arguments": {"path": "."}}</tool_call>'),
           "Found z.txt")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "list files"))
    assert any(e == "tool.call" and d["tool"] == "list_dir" for e, d in ev)
    assert not any(e == "message.delta" and "<tool_call>" in d["text"] for e, d in ev)


def test_llm_failure_is_reported_and_thread_recovers(container, agent):
    class Boom(ScriptedChatModel):
        def _generate(self, *a, **k):
            raise RuntimeError("connection refused")

    container.agent.llm_override = lambda: Boom(script=[], calls=[])
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "hi"))
    assert ev[-1][0] == "error" and ev[-1][1]["recoverable"]
    script(container, "Hello again")
    ev = consume(agent.stream_chat(t, "hi again"))
    assert ev[-2][1]["text"] == "Hello again"


def test_mock_mode_end_to_end(container, agent, workspace):
    """No override: the in-process mock model (used when llama-server is absent) drives a real tool call."""
    (workspace / "doc.pdf").write_bytes(b"%PDF")
    container.agent.llm_override = None
    container.llama.state = "mock"
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "list my files"))
    assert any(e == "tool.result" and d["ok"] for e, d in ev)
    assert "doc.pdf" in ev[-2][1]["text"]


def test_thread_listing_and_titles(container, agent):
    script(container, "hi")
    t = agent.create_thread()["thread_id"]
    consume(agent.stream_chat(t, "Summarize my invoices please"))
    th = agent.list_threads()[0]
    assert th["thread_id"] == t and th["title"] == "Summarize my invoices please"
    msgs = agent.get_thread(t)["messages"]
    assert msgs[0] == {"role": "user", "content": "Summarize my invoices please", "context_files": []}
    agent.delete_thread(t)
    assert agent.list_threads() == []


def test_tool_filtering_per_turn_and_kept_on_approval_resume(container, agent, workspace):
    """Only relevant tool schemas are sent; an approval resumes with the same groups (SPEC §15.6)."""
    import docx

    docx.Document().save(str(workspace / "memo.docx"))  # exists → word_create is a Tier 3 overwrite
    m = ScriptedChatModel(script=[[("word_create", {"output_path": "memo.docx", "title": "Memo",
                                                    "content": "Hello **team**"})], "Updated memo.docx."],
                          calls=[], bound=[])
    container.agent.llm_override = lambda: m
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "Rewrite the Word memo"))
    assert names(ev)[-2:] == ["approval.required", "run.paused"]
    first = set(m.bound[0])
    assert "word_create" in first and "list_dir" in first
    assert not first & {"ppt_create", "zip_extract", "excel_transform", "outlook_list_events"}
    assert "Tool tips" in m.calls[0][0].content and "word_fill_template" in m.calls[0][0].content
    ap = ev[-2][1]
    consume(agent.stream_approve(t, ap["approval_id"], "approve"))
    assert set(m.bound[-1]) == first  # same tool set after the approval
    # a follow-up turn keeps the previous groups and adds new ones
    m.script = [[("list_dir", {"path": "."})], "ok"]
    consume(agent.stream_chat(t, "now make slides from it"))
    later = set(m.bound[-1])
    assert "ppt_create" in later and "word_create" in later
