"""v1.5 Core Completeness (SPEC §20): scheduler, notifications, chat search/pin, backups outside the
workspace, clipboard screenshots."""
import base64
import io
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.errors import ValidationFailed
from core.scheduler import describe, parse_cron, parse_sse, parse_when
from tests.conftest import parse_sse as parse_sse_text

TZ = timezone(timedelta(hours=5, minutes=30))


def at(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=TZ)


# ---------------------------------------------------------------------------
# when: presets + cron
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text,cron", [
    ("Every weekday at 09:00", "0 9 * * 1-5"),
    ("every friday at 17:00", "0 17 * * 5"),
    ("Every Mondays at 8:30 am", "30 8 * * 1"),
    ("Daily at 18:00", "0 18 * * *"),
    ("every day at 6pm", "0 18 * * *"),
    ("Monthly on the 1st at 09:00", "0 9 1 * *"),
    ("monthly on the 22nd at 7:05 pm", "5 19 22 * *"),
    ("Every hour", "0 * * * *"),
    ("*/15 9-17 * * mon-fri", "*/15 9-17 * * mon-fri"),
])
def test_presets_and_cron_parse(text, cron):
    assert parse_when(text).expr == parse_cron(cron).expr
    assert parse_when(text) == parse_cron(cron) or parse_when(text).minutes == parse_cron(cron).minutes


@pytest.mark.parametrize("bad", ["", "sometimes", "every blursday at 9", "daily at 25:00", "monthly on the 32nd at 9",
                                 "61 * * * *", "* * *", "*/0 * * * *", "5-1 * * * *"])
def test_bad_schedules_are_rejected_with_help(bad):
    with pytest.raises(ValidationFailed):
        parse_when(bad)


def test_next_run_maths():
    wk = parse_when("Every weekday at 09:00")
    assert wk.next_after(at(2026, 12, 11, 9, 0)) == at(2026, 12, 14, 9)      # Fri 09:00 → Mon 09:00
    assert wk.next_after(at(2026, 12, 12, 10)) == at(2026, 12, 14, 9)        # Sat → Mon
    assert wk.next_after(at(2026, 12, 14, 8, 59)) == at(2026, 12, 14, 9)
    fri = parse_when("Every Friday at 17:00")
    assert fri.next_after(at(2026, 12, 8, 12)) == at(2026, 12, 11, 17)
    m31 = parse_when("Monthly on the 31st at 09:00")
    assert m31.next_after(at(2027, 2, 1)) == at(2027, 3, 31, 9)              # February has no 31st
    q = parse_cron("*/15 9-10 * * *")
    assert q.next_after(at(2026, 12, 8, 10, 50)) == at(2026, 12, 9, 9, 0)
    both = parse_cron("0 9 13 * 5")                                          # 13th OR Friday
    assert both.next_after(at(2026, 12, 8)) == at(2026, 12, 11, 9)
    assert describe(wk) == "Every weekday at 09:00" and describe(fri) == "Every Friday at 17:00"
    assert describe(m31) == "Monthly on the 31st at 09:00" and describe(parse_when("daily at 6pm")) == "Daily at 18:00"


# ---------------------------------------------------------------------------
# scheduler + safety rule
# ---------------------------------------------------------------------------
SKILL = ("---\nname: Tidy notes\ndescription: test\nsteps:\n  - Write a note\n  - Delete old.txt\n"
         "inputs:\n  - name: who\n    prompt: Who\n---\n")


@pytest.fixture
def sched(client, workspace):
    from llm.mock import ScriptedChatModel

    c = client.container
    c.skills.create(SKILL, "tidy-notes")
    now = [at(2026, 12, 14, 8, 0)]  # a Monday
    c.scheduler.clock = lambda: now[0]
    c.settings.update({"hitl": {"tier2_requires_approval": True}})  # scheduled runs must NOT ask for Tier 2
    (workspace / "old.txt").write_text("old")
    llm = ScriptedChatModel(script=[
        [("write_text_file", {"path": str(workspace / "note.txt"), "content": "hi"})],
        [("delete_path", {"path": str(workspace / "old.txt")})],
        "All done."], calls=[], bound=[])
    c.agent.llm_override = lambda: llm
    return c, now, llm


def test_schedule_crud_and_validation(client, sched):
    c, now, _ = sched
    ws_id = client.get("/api/workspaces").json()[0]["id"]
    r = client.post("/api/schedules", json={"name": "Morning tidy", "skill_id": "tidy-notes", "workspace_id": ws_id,
                                            "inputs": {"who": "me"}, "cron_or_preset": "Every weekday at 09:00"})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["description"] == "Every weekday at 09:00" and s["next_run_at"].startswith("2026-12-14T09:00")
    assert client.post("/api/schedules", json={"name": "x", "skill_id": "nope", "cron_or_preset": "daily at 9"}).status_code == 404
    assert client.post("/api/schedules", json={"name": "x", "skill_id": "tidy-notes", "inputs": {"who": "a"},
                                               "cron_or_preset": "whenever"}).status_code == 422
    assert client.post("/api/schedules", json={"name": "x", "skill_id": "tidy-notes",
                                               "cron_or_preset": "daily at 9"}).status_code == 422  # missing input
    p = client.patch(f"/api/schedules/{s['id']}", json={"cron_or_preset": "Every Friday at 17:00", "enabled": False})
    assert p.json()["next_run_at"].startswith("2026-12-18T17:00") and p.json()["enabled"] is False
    lst = client.get("/api/schedules")
    assert lst.headers["X-Schedules-Paused"] == "0" and lst.json()[0]["skill_name"] == "Tidy notes"
    assert lst.json()[0]["workspace_label"] == "ws"
    st = client.put("/api/schedules/state", json={"paused": True}).json()
    assert st["paused"] and "Every weekday at 09:00" in st["presets"]
    assert client.delete(f"/api/schedules/{s['id']}").status_code == 204
    assert client.get("/api/schedules").json() == []


def test_due_pause_and_missed(sched):
    c, now, _ = sched
    s = c.scheduler.create({"name": "t", "skill_id": "tidy-notes", "inputs": {"who": "a"},
                            "cron_or_preset": "Daily at 09:00"})
    assert c.scheduler.due() == []
    now[0] = at(2026, 12, 14, 9, 0)
    assert [r["id"] for r in c.scheduler.due()] == [s["id"]]
    c.scheduler.set_paused(True)
    assert c.scheduler.due() == []
    c.scheduler.set_paused(False)
    # Star Desk was closed for two days: skipped, not run late
    now[0] = at(2026, 12, 16, 12, 0)
    assert c.scheduler.mark_missed() == 1
    s2 = c.scheduler.get(s["id"])
    assert s2["last_status"] == "missed" and s2["next_run_at"].startswith("2026-12-17T09:00")
    assert c.scheduler.due() == []


def test_scheduled_run_autoruns_tier2_and_pauses_on_tier3(client, sched, workspace):
    c, now, llm = sched
    s = c.scheduler.create({"name": "Morning tidy", "skill_id": "tidy-notes", "inputs": {"who": "Priya"},
                            "cron_or_preset": "Every weekday at 09:00"})
    now[0] = at(2026, 12, 14, 9, 0)
    res = c.scheduler.run(s["id"])
    # Tier 2 write ran without asking (even though the Tier 2 setting says ask) ...
    assert (workspace / "note.txt").read_text() == "hi"
    # ... the Tier 3 delete is waiting for the user
    assert res["status"] == "needs_approval" and (workspace / "old.txt").exists()
    row = c.scheduler.get(s["id"])
    assert row["last_status"] == "needs_approval" and row["last_thread_id"] == res["thread_id"]
    assert row["next_run_at"].startswith("2026-12-15T09:00") and row["last_run_at"].startswith("2026-12-14T09:00")
    prompt = llm.calls[0][-1].content
    assert 'Run the playbook "Tidy notes"' in prompt and "Who: Priya" in prompt
    # notification for the desktop
    n = client.get("/api/notifications").json()["items"]
    assert n[-1]["kind"] == "approval" and n[-1]["thread_id"] == res["thread_id"] and "Morning tidy" in n[-1]["title"]
    assert "old.txt" in n[-1]["body"]
    t = client.get(f"/api/chat/threads/{res['thread_id']}").json()
    assert t["title"] == "⏰ Morning tidy" and t["pending_approval"]["tier"] == 3
    assert client.get("/api/chat/threads").json()[0]["source"] == "schedule"
    # the user approves in the app → run finishes
    ap = t["pending_approval"]
    r = client.post("/api/chat/approve", json={"thread_id": res["thread_id"], "approval_id": ap["approval_id"],
                                               "decision": "approve"})
    assert "run.completed" in [e for e, _ in parse_sse_text(r.text)]
    assert not (workspace / "old.txt").exists()


def test_run_now_failure_is_reported(client, sched):
    c, now, _ = sched
    s = c.scheduler.create({"name": "Broken", "skill_id": "tidy-notes", "inputs": {"who": "a"},
                            "cron_or_preset": "Daily at 09:00"})
    c.skills.delete("tidy-notes")
    assert client.post(f"/api/schedules/{s['id']}/run-now").json()["started"]
    for _ in range(100):
        if c.scheduler.get(s["id"])["last_status"] not in (None, "running"):
            break
        time.sleep(0.05)
    assert c.scheduler.get(s["id"])["last_status"].startswith("failed: ")
    assert c.notify.since(0)[-1]["kind"] == "failed"


def test_events_stream_and_parse_helper(client):
    c = client.container
    assert parse_sse('event: approval.required\ndata: {"actions": []}\n\n') == [("approval.required", {"actions": []})]
    assert client.get("/api/notifications?after=0").json() == {"items": [], "last_id": 0}
    c.notify.publish("info", "hello", "world")
    items = c.notify.wait(0, 0.1)
    assert items[0]["title"] == "hello" and c.notify.wait(1, 0.05) == []


# ---------------------------------------------------------------------------
# chat search & pin
# ---------------------------------------------------------------------------
def test_chat_search_pin_and_backfill(client, workspace):
    from llm.mock import ScriptedChatModel

    c = client.container
    llm = ScriptedChatModel(script=["The GST total is 4,200.", "Sure."], calls=[], bound=[])
    c.agent.llm_override = lambda: llm
    r1 = client.post("/api/chat/stream", json={"message": "What is the GST total in the invoices?"})
    t1 = r1.headers.get("X-Thread-Id") or client.get("/api/chat/threads").json()[0]["thread_id"]
    client.post("/api/chat/stream", json={"message": "Draft a leave letter"})
    ids = {t["title"]: t["thread_id"] for t in client.get("/api/chat/threads").json()}
    assert [t["thread_id"] for t in client.get("/api/chat/threads?q=gst").json()] == [t1]
    assert [t["thread_id"] for t in client.get("/api/chat/threads?q=4,200").json()] == [t1]  # assistant text too
    assert client.get("/api/chat/threads?q=100%").json() == []
    # a pre-v1.5 thread (no search text yet) is back-filled from its messages
    c.db.execute("UPDATE threads SET search_text=NULL WHERE thread_id=?", (t1,))
    assert [t["thread_id"] for t in client.get("/api/chat/threads?q=GST").json()] == [t1]
    # pin moves it to the top
    assert "Draft a leave letter" in ids
    assert client.patch(f"/api/chat/threads/{t1}", json={"pinned": True}).json()["pinned"] is True
    top = client.get("/api/chat/threads").json()[0]
    assert top["thread_id"] == t1 and top["pinned"] is True
    assert client.patch(f"/api/chat/threads/{t1}", json={"title": "GST check"}).json()["title"] == "GST check"
    assert client.patch("/api/chat/threads/th_nope", json={"pinned": True}).status_code == 404


# ---------------------------------------------------------------------------
# backups in %APPDATA%\StarDesk\history\<workspace_id>
# ---------------------------------------------------------------------------
def test_backups_live_outside_the_workspace_and_undo(client, workspace):
    from tools.base import execute_call

    c = client.container
    ws_id = client.get("/api/workspaces").json()[0]["id"]
    f = workspace / "a.txt"
    f.write_text("v1")
    ctx = c.agent._deps(None, None).make_ctx(None)
    r = execute_call(ctx, "write_text_file", {"path": str(f), "content": "v2"})
    assert r.ok and f.read_text() == "v2"
    assert not (workspace / ".cowork_history").exists()
    hist = Path(os.environ["COWORK_DATA_DIR"]) / "history" / ws_id
    backups = list(hist.iterdir())
    assert len(backups) == 1 and backups[0].read_text() == "v1"
    client.post(f"/api/history/{r.op_id}/undo")
    assert f.read_text() == "v1"


def test_legacy_cowork_history_entries_still_undo(client, workspace):
    c = client.container
    f = workspace / "b.txt"
    f.write_text("new")
    legacy = workspace / ".cowork_history"
    legacy.mkdir()
    bp = legacy / "20260101-000000-000_abcd1234_b.txt"
    bp.write_text("old")
    from security.backup import fingerprint

    c.db.execute("INSERT INTO operations(op_id,tool,tier,summary,created_at,status) VALUES "
                 "('op_legacy','write_text_file',3,'Overwrite b.txt',?, 'ok')",
                 (datetime.now(timezone.utc).isoformat(),))
    c.db.execute("INSERT INTO op_files(op_id,workspace,path,action,backup_path,sha256_after) VALUES "
                 "('op_legacy',?,?,?,?,?)", (str(workspace), str(f), "overwritten", str(bp), fingerprint(f)))
    r = client.post("/api/history/op_legacy/undo").json()
    assert r["restored"] == [str(f)] and f.read_text() == "old"


# ---------------------------------------------------------------------------
# Ctrl+V screenshots
# ---------------------------------------------------------------------------
def _png() -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", (900, 200), "white")
    font = None
    for cand in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf"):
        if Path(cand).exists():
            font = ImageFont.truetype(cand, 48)
    ImageDraw.Draw(im).text((20, 60), "Invoice total 4200", fill="black", font=font or ImageFont.load_default())
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_clipboard_upload_is_readable_but_not_writable(client):
    from core.errors import SandboxViolation
    from tools.base import execute_call

    c = client.container
    data = "data:image/png;base64," + base64.b64encode(_png()).decode()
    r = client.post("/api/uploads/clipboard", json={"data_base64": data, "mime": "image/png"})
    assert r.status_code == 200
    p = Path(r.json()["path"])
    assert p.parent == c.clipboard_dir and p.suffix == ".png" and p.exists()
    assert client.post("/api/uploads/clipboard", json={"data_base64": "aGk=", "mime": "text/plain"}).status_code == 422
    assert client.post("/api/uploads/clipboard", json={"data_base64": "@@@", "mime": "image/png"}).status_code == 422
    # readable by the OCR tool and as chat context, outside every workspace
    ctx = c.agent._deps(None, None).make_ctx(None)
    out = execute_call(ctx, "pdf_extract_text", {"path": str(p)})
    assert out.ok and "4200" in out.data.get("text", "") + out.summary + str(out.data)
    c.agent._context_info([str(p)])
    # never writable
    with pytest.raises(SandboxViolation):
        c.sandbox.resolve(str(c.clipboard_dir / "x.txt"), for_write=True)
    assert not execute_call(ctx, "write_text_file", {"path": str(c.clipboard_dir / "x.txt"), "content": "x"}).ok
    assert not execute_call(ctx, "delete_path", {"path": str(p)}).ok and p.exists()
    assert not execute_call(ctx, "move_path", {"src": str(p), "dest": "moved.png"}).ok and p.exists()


def test_clipboard_cleanup_after_7_days(container):
    old = container.clipboard_dir / "old.png"
    new = container.clipboard_dir / "new.png"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    t = time.time() - 8 * 86400
    os.utime(old, (t, t))
    assert container.clean_clipboard() == 1
    assert not old.exists() and new.exists()
