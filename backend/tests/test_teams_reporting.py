"""v2.5 team reporting (SPEC §36): job results — never chats — to a Teams channel, through an outbox."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from core import team_report as tr
from core.errors import NotFound, ValidationFailed
from core.policy import PolicyLocked
from llm.mock import ScriptedChatModel

WORKFLOW = "https://prod-12.westeurope.logic.azure.com/workflows/abc/triggers/manual/paths/invoke?sig=x"
LEGACY = "https://acme.webhook.office.com/webhookb2/abc/IncomingWebhook/def/ghi"
SKILL = ("---\nname: Tidy notes\ndescription: test\nsteps:\n  - Write a note\n"
         "inputs:\n  - name: who\n    prompt: Who\n    default: me\n---\n")


class FakeTeams:
    """Records posts; can be switched offline or made to answer an HTTP status."""

    def __init__(self):
        self.posts: list[tuple[str, dict]] = []
        self.offline = False
        self.status = 200
        self.headers: dict = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.offline:
            raise httpx.ConnectError("no network")
        if self.status == 200:
            self.posts.append((str(request.url), json.loads(request.content)))
        return httpx.Response(self.status, text="ok" if self.status == 200 else "nope", headers=self.headers)


@pytest.fixture
def teams(monkeypatch):
    f = FakeTeams()
    monkeypatch.setattr(tr, "TRANSPORT", httpx.MockTransport(f.handler))
    monkeypatch.setattr(tr, "MIN_GAP_S", 0.0)
    return f


@pytest.fixture
def rep(container, teams):
    c = container
    c.team.stop()  # tests drive flush() themselves
    c.team.set_webhook(WORKFLOW)
    c.settings.update({"team_report": {"enabled": True}})
    return c


def _texts(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------------------
# payloads and URLs
# ---------------------------------------------------------------------------
def test_url_kinds_and_validation():
    assert tr.url_kind(WORKFLOW) == "workflow"
    assert tr.url_kind("https://default123.environment.api.powerplatform.com/powerautomate/x") == "workflow"
    assert tr.url_kind(LEGACY) == "legacy"
    assert tr.url_kind("https://outlook.office.com/webhook/abc") == "legacy"
    for bad in ("http://acme.webhook.office.com/x", "https://example.com/hook", "ftp://x", ""):
        with pytest.raises(ValidationFailed):
            tr.url_kind(bad)


def _rec(**kw):
    r = {"source": "schedule", "task": "Morning tidy", "trigger": "Schedule (Daily at 09:00)", "status": "success",
         "pc": "DESK-3 (priya)", "started_at": "09 Dec 2026 09:00", "duration_ms": 75000, "brief": "wrote a.xlsx"}
    r.update(kw)
    return r


def test_adaptive_and_message_cards():
    a = tr.build_payload(WORKFLOW, [_rec()])
    card = a["attachments"][0]["content"]
    assert a["type"] == "message" and card["type"] == "AdaptiveCard"
    facts = {f["title"]: f["value"] for f in card["body"][1]["facts"]}
    assert facts["Result"] == "✅ Success" and facts["When"].endswith("took 1 min 15 s") and facts["PC"] == "DESK-3 (priya)"
    assert "Reason" not in facts
    m = tr.build_payload(LEGACY, [_rec(status="failed", error_code="NOT_FOUND", reason="Invoices folder not found")])
    assert m["@type"] == "MessageCard" and m["themeColor"] == "D63333"
    facts = {f["name"]: f["value"] for f in m["sections"][0]["facts"]}
    assert facts["Reason"] == "NOT_FOUND – Invoices folder not found" and facts["Result"] == "❌ Failed"
    batch = tr.build_payload(WORKFLOW, [_rec(), _rec(task="Intake", status="failed")])
    assert batch["attachments"][0]["content"]["body"][0]["text"] == "2 job results from DESK-3 (priya) (1 failed)"


# ---------------------------------------------------------------------------
# what is reported
# ---------------------------------------------------------------------------
def test_off_by_default_and_needs_a_url(container, teams):
    c = container
    c.team.stop()
    assert c.settings.get("team_report.enabled") is False
    assert c.team.report("schedule", "x", "ok") is None
    c.settings.update({"team_report": {"enabled": True}})
    assert c.team.report("schedule", "x", "ok") is None  # no webhook yet
    assert c.team.state()["url_set"] is False and c.team.queued() == 0


def test_chats_are_never_reported(rep, teams, workspace):
    c = rep
    m = ScriptedChatModel(script=[[("write_text_file", {"path": str(workspace / "n.txt"), "content": "x"})], "Done."],
                          calls=[])
    c.agent.llm_override = lambda: m
    c.settings.update({"hitl": {"tier2_requires_approval": False}})
    tid = c.agent.create_thread("chat")["thread_id"]
    list(c.agent.stream_chat(tid, "write a note"))
    assert c.team.report("chat", "x", "ok") is None and c.team.report("quick_prompt", "x", "ok") is None
    assert c.team.queued() == 0 and c.team.flush() == 0 and teams.posts == []


def test_schedule_success_with_outputs(rep, teams, workspace):
    c = rep
    c.skills.create(SKILL, "tidy-notes")
    m = ScriptedChatModel(script=[[("write_text_file", {"path": str(workspace / "Report jdoe@corp.com.txt"),
                                                         "content": "x"})], "All done."], calls=[])
    c.agent.llm_override = lambda: m
    s = c.scheduler.create({"name": "Morning tidy", "skill_id": "tidy-notes", "cron_or_preset": "Daily at 09:00"})
    assert c.scheduler.run(s["id"])["status"] == "ok"
    assert c.team.queued() == 1 and c.team.flush() == 1
    url, payload = teams.posts[0]
    assert url == WORKFLOW
    facts = {f["title"]: f["value"] for f in payload["attachments"][0]["content"]["body"][1]["facts"]}
    assert facts["Task"] == "Morning tidy (Schedule)" and facts["Started by"] == "Schedule (Daily at 09:00)"
    assert facts["Result"] == "✅ Success" and "wrote Report <EMAIL>" in facts["Brief"] and "jdoe" not in facts["Brief"]  # redacted
    assert "All done" not in _texts(payload) and "write a note" not in _texts(payload)  # no model text
    q = c.agent.audit.query(source="team_report")
    rows = q.get("items") or q.get("rows") or []
    assert rows and rows[0]["ok"] and "1 job result" in rows[0]["summary"] and WORKFLOW not in json.dumps(rows)


def test_hide_file_names_and_label(rep, teams, workspace):
    c = rep
    c.settings.update({"team_report": {"hide_file_names": True, "label": "Accounts – Desk 3"}})
    c.team.report("hot_folder", "Intake", "ok", trigger=f"New file {c.team.file_label('/x/Salary Priya.pdf')}",
                  outputs=[str(workspace / "a.xlsx"), str(workspace / "b.xlsx"), str(workspace / "c.csv")])
    c.team.flush()
    text = _texts(teams.posts[0][1])
    assert "Salary" not in text and "(.pdf)" in text and "2 .xlsx files" in text and "1 .csv file" in text
    assert "Accounts – Desk 3 · " in text


def test_sources_can_be_switched_off(rep, teams):
    c = rep
    c.settings.update({"team_report": {"sources": {"hot_folder": False}}})
    assert c.team.report("hot_folder", "x", "ok") is None
    assert c.team.report("flow", "x", "ok") is not None
    with pytest.raises(ValidationFailed):
        c.settings.update({"team_report": {"sources": {"chat": True}}})
    with pytest.raises(ValidationFailed):
        c.settings.update({"team_report": {"webhook_url": WORKFLOW}})


def test_failure_reason_and_email_trigger(rep, teams):
    c = rep
    from core.email_triggers import Mail

    mail = Mail(entry_id="e1", sender_email="a@b.com", sender_name="A", subject="Salary of Priya ABCPE1234F",
                received=datetime.now(timezone.utc), body="secret body", attachments=["x.pdf"])
    with pytest.raises(NotFound):
        c.email.run_fn({"name": "Invoices in", "skill_id": "no-such-skill"}, mail, ["/tmp/x.pdf"])
    c.team.flush()
    text = _texts(teams.posts[0][1])
    assert "Invoices in (Email trigger)" in text and "❌ Failed" in text and "NOT_FOUND" in text
    assert "1 attachment" in text and "Salary" not in text and "secret body" not in text


def test_flow_and_skill_runs(rep, teams, client, workspace):
    c = rep
    f = c.flows.save({"name": "Write note", "steps": [{"tool": "write_text_file",
                                                       "args": {"path": str(workspace / "f.txt"), "content": "x"}}]})
    list(c.flow_runner.stream(f["id"])[1])
    bad = c.flows.save({"name": "Broken", "steps": [{"tool": "read_text_file", "args": {"path": "missing.txt"}}]})
    list(c.flow_runner.stream(bad["id"])[1])
    list(c.flow_runner.stream(f["id"], None, True)[1])  # dry run: not reported
    c.skills.create(SKILL, "tidy-notes")
    m = ScriptedChatModel(script=["Nothing to do."], calls=[])
    c.agent.llm_override = lambda: m
    r = client.post("/api/skills/tidy-notes/run", json={"inputs": {"who": "a"}})
    tid = r.headers["X-Thread-Id"]
    # a follow-up chat in the same thread is a chat: not reported
    m.script.append("ok")
    list(c.agent.stream_chat(tid, "thanks"))
    c.team.flush()
    text = " ".join(_texts(p) for _, p in teams.posts)
    assert "Write note (Flow)" in text and "wrote f.txt" in text
    assert "Broken (Flow)" in text and "FLOW_STEP_FAILED" in text
    assert "Tidy notes (Skill run)" in text and "▶ Run" in text
    assert text.count("(Skill run)") == 1 and text.count("Write note (Flow)") == 1


def test_waiting_then_final_after_approval(rep, teams, client, workspace):
    c = rep
    c.skills.create(SKILL, "tidy-notes")
    (workspace / "old.txt").write_text("x")
    m = ScriptedChatModel(script=[[("delete_path", {"path": str(workspace / "old.txt")})], "Deleted."], calls=[])
    c.agent.llm_override = lambda: m
    c.settings.update({"team_report": {"approval_wait_minutes": 30}})
    s = c.scheduler.create({"name": "Cleanup", "skill_id": "tidy-notes", "cron_or_preset": "Daily at 09:00"})
    res = c.scheduler.run(s["id"])
    assert res["status"] == "needs_approval"
    assert c.team.queued() == 1 and c.team.flush() == 0  # waiting is held for 30 minutes
    # approved within the 30 minutes: only the final result is posted
    ap = client.get(f"/api/chat/threads/{res['thread_id']}").json()["pending_approval"]
    client.post("/api/chat/approve", json={"thread_id": res["thread_id"], "approval_id": ap["approval_id"],
                                           "decision": "approve"})
    assert c.team.flush() == 1
    text = _texts(teams.posts[0][1])
    assert "✅ Success" in text and "Cleanup (Schedule)" in text and "Waiting" not in text


def test_waiting_posted_after_delay(rep, teams, workspace):
    c = rep
    now = [datetime.now(timezone.utc)]
    c.team.clock = lambda: now[0]
    c.team.report("schedule", "Cleanup", "needs_approval", message="Delete old.txt", thread_id="th_x")
    assert c.team.flush() == 0
    now[0] += timedelta(minutes=31)
    assert c.team.flush() == 1
    assert "⏸️ Waiting for approval" in _texts(teams.posts[0][1]) and "Waiting for: Delete old.txt" in _texts(teams.posts[0][1])
    # the approval comes later: the final result follows as its own card
    c.team.run_finished("th_x", {"status": "completed", "outputs": []})
    assert c.team.flush() == 1 and "✅ Success" in _texts(teams.posts[1][1])


# ---------------------------------------------------------------------------
# outbox: offline, retry, batching, limits
# ---------------------------------------------------------------------------
def test_offline_then_delivered_and_batched(rep, teams):
    c = rep
    now = [datetime.now(timezone.utc)]
    c.team.clock = lambda: now[0]
    teams.offline = True
    for i in range(3):
        c.team.report("schedule", f"Job {i}", "ok" if i else "failed", message="boom" if not i else None)
    assert c.team.flush() == 0 and c.team.queued() == 3 and c.team.last["ok"] is False
    now[0] += timedelta(seconds=10)
    assert c.team.flush() == 0  # backoff: not yet
    teams.offline = False
    now[0] += timedelta(seconds=31)
    assert c.team.flush() == 3 and c.team.queued() == 0
    assert len(teams.posts) == 1  # one card for the three
    assert "3 job results" in _texts(teams.posts[0][1]) and "(1 failed)" in _texts(teams.posts[0][1])


def test_batch_limit_and_backoff_growth(rep, teams):
    c = rep
    now = [datetime.now(timezone.utc)]
    c.team.clock = lambda: now[0]
    for i in range(12):
        c.team.report("flow", f"F{i}", "ok")
    assert c.team.flush() == 12 and len(teams.posts) == 2  # 10 + 2
    teams.offline = True
    c.team.report("flow", "late", "ok")
    c.team.flush()
    now[0] += timedelta(seconds=31)
    c.team.flush()
    row = c.db.one("SELECT attempts, next_try_at FROM team_report_outbox")
    assert row["attempts"] == 2
    assert datetime.fromisoformat(row["next_try_at"]) - now[0] >= timedelta(seconds=59)


def test_429_retry_after_and_4xx_drop_and_old_drop(rep, teams):
    c = rep
    now = [datetime.now(timezone.utc)]
    c.team.clock = lambda: now[0]
    teams.status, teams.headers = 429, {"Retry-After": "120"}
    c.team.report("flow", "a", "ok")
    c.team.flush()
    row = c.db.one("SELECT next_try_at FROM team_report_outbox")
    assert datetime.fromisoformat(row["next_try_at"]) - now[0] >= timedelta(seconds=119)
    teams.status, teams.headers = 400, {}
    now[0] += timedelta(seconds=121)
    c.team.flush()
    assert c.team.queued() == 0  # refused for good: dropped
    teams.offline = True
    c.team.report("flow", "b", "ok")
    now[0] += timedelta(days=8)
    c.team.flush()
    assert c.team.queued() == 0  # older than 7 days


def test_reporting_never_breaks_a_job(rep, teams, monkeypatch):
    c = rep
    monkeypatch.setattr(c.team, "_report", lambda *a, **k: 1 / 0)
    assert c.team.report("schedule", "x", "ok") is None


# ---------------------------------------------------------------------------
# API, test message, policy
# ---------------------------------------------------------------------------
def test_api_webhook_and_test_message(client, teams):
    c = client.container
    c.team.stop()
    st = client.get("/api/team-report").json()
    assert st["enabled"] is False and st["url_set"] is False and st["queued"] == 0
    assert client.put("/api/team-report/webhook", json={"url": "https://evil.example.com/x"}).status_code == 422
    st = client.put("/api/team-report/webhook", json={"url": LEGACY}).json()
    assert st["url_set"] and st["host"] == "acme.webhook.office.com" and st["kind"] == "legacy"
    assert LEGACY not in json.dumps(client.get("/api/settings").json())  # stored as a secret, never echoed
    r = client.post("/api/team-report/test")
    assert r.status_code == 200 and r.json()["last"]["ok"] and teams.posts[0][1]["@type"] == "MessageCard"
    assert "Test message" in _texts(teams.posts[0][1])
    teams.status = 404
    assert client.post("/api/team-report/test").status_code == 422
    assert client.delete("/api/team-report/webhook").json()["url_set"] is False


def test_policy_sets_and_locks_reporting(tmp_path, monkeypatch, teams, workspace):
    from api.app import Container

    f = tmp_path / "policy.json"
    f.write_text(json.dumps({"TeamReporting": 1, "TeamsWebhookUrl": WORKFLOW, "TeamReportLabel": "Desk 9",
                             "TeamReportHideFileNames": 1}), encoding="utf-8")
    monkeypatch.setenv("COWORK_POLICY_FILE", str(f))
    c = Container(data=tmp_path / "appdata", start_llama=False)
    try:
        c.team.stop()
        st = c.team.state()
        assert st["enabled"] and st["url_set"] and st["url_locked"] and st["label"] == "Desk 9"
        assert "TeamsWebhookUrl" not in c.settings.policy.public()["values"]
        assert WORKFLOW not in json.dumps(st) and WORKFLOW not in json.dumps(c.settings.public())
        with pytest.raises(PolicyLocked):
            c.team.set_webhook(LEGACY)
        with pytest.raises(PolicyLocked):
            c.settings.update({"team_report": {"enabled": False}})
        c.team.report("schedule", "Payroll", "ok", outputs=[str(workspace / "pay.xlsx")])
        assert c.team.flush() == 1 and "Desk 9 · " in _texts(teams.posts[0][1]) and "pay.xlsx" not in _texts(teams.posts[0][1])
    finally:
        c.shutdown()
    bad = tr.url_kind
    assert bad(WORKFLOW)
    from core import policy

    p = policy.parse({"TeamsWebhookUrl": "https://example.com/x", "TeamReporting": 0})
    assert "team_report.webhook_url" not in p.values and p.values["team_report.enabled"] is False
    assert any("TeamsWebhookUrl" in x for x in p.problems)


def test_scrub_paths_and_hidden_names():
    msg = r"The flow stopped at step 'Read statement.txt': File not found: C:\Users\priya\OneDrive - Acme\In\statement.txt"
    assert tr.scrub(msg) == "The flow stopped at step 'Read statement.txt': File not found: statement.txt"
    assert tr.scrub(msg, True) == "The flow stopped at step 'Read [.txt file]': File not found: [.txt file]"
    assert tr.scrub("3/4 done; see https://intranet.acme/x/y; v2.5.0") == "3/4 done; see https://intranet.acme/x/y; v2.5.0"
    assert tr.scrub("Folder /srv/share/Inbox is missing") == "Folder Inbox is missing"
    assert "ABCPE1234F" not in tr.scrub("PAN ABCPE1234F") and "corp.com" not in tr.scrub("ask jdoe@corp.com")
