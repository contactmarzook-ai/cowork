"""v1.9: audit log, run metrics / Run Inspector, JSON-line logs, Doctor + fixes, redacted support bundle (SPEC §24)."""
from __future__ import annotations

import csv
import io
import json
import logging
import sqlite3
import zipfile

import pytest
from langchain_core.messages import AIMessage

from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse


def script(c, *items):
    m = ScriptedChatModel(script=list(items), calls=[])
    c.agent.llm_override = lambda: m
    return m


def run(c, tid, text, **kw):
    return parse_sse("".join(c.agent.stream_chat(tid, text, **kw)))


# ---------------------------------------------------------------------------
# audit log
# ---------------------------------------------------------------------------
def test_audit_records_auto_approved_edited_rejected(container, workspace, monkeypatch):
    import tools.files as files_mod

    c, a = container, container.agent
    monkeypatch.setattr(files_mod, "send2trash", lambda p: __import__("os").remove(p))
    (workspace / "a.txt").write_text("hello")
    for n in ("x.txt", "y.txt", "z.txt"):
        (workspace / n).write_text(n)
    # Tier 1 → auto
    script(c, [("list_dir", {"path": "."})], "One file.")
    t = a.create_thread()["thread_id"]
    ev = run(c, t, "what files?")
    run_id = ev[0][1]["run_id"]
    rows = a.audit.for_run(run_id)
    assert len(rows) == 1 and rows[0]["tool"] == "list_dir" and rows[0]["approval_status"] == "auto"
    assert rows[0]["ok"] is True and rows[0]["tier"] == 1 and rows[0]["source"] == "chat"
    assert rows[0]["target_paths"] == ["."] and rows[0]["duration_ms"] is not None and rows[0]["llm_mode"] == "local"
    # Tier 3 → approved
    script(c, [("delete_path", {"path": "x.txt"})], "Deleted.")
    t2 = a.create_thread()["thread_id"]
    ap = next(d for e, d in run(c, t2, "delete x.txt") if e == "approval.required")
    ev = parse_sse("".join(a.stream_approve(t2, ap["approval_id"], "approve")))
    r = a.audit.for_run(ev[0][1]["run_id"])
    assert [(x["tool"], x["approval_status"], x["ok"], x["tier"]) for x in r] == [("delete_path", "approved", True, 3)]
    assert r[0]["target_paths"] == ["x.txt"]
    # Tier 3 with edited args → edited (and the edited path is what gets audited)
    script(c, [("delete_path", {"path": "y.txt"})], "Deleted.")
    t3 = a.create_thread()["thread_id"]
    ap = next(d for e, d in run(c, t3, "delete y.txt") if e == "approval.required")
    cid = ap["actions"][0]["call_id"]
    ev = parse_sse("".join(a.stream_approve(t3, ap["approval_id"], "approve", {cid: {"path": "z.txt"}})))
    r = a.audit.for_run(ev[0][1]["run_id"])
    assert r[0]["approval_status"] == "edited" and r[0]["target_paths"] == ["z.txt"]
    assert not (workspace / "z.txt").exists() and (workspace / "y.txt").exists()
    # rejected
    script(c, [("delete_path", {"path": "a.txt"})], "OK, kept it.")
    t4 = a.create_thread()["thread_id"]
    ap = next(d for e, d in run(c, t4, "delete a.txt") if e == "approval.required")
    ev = parse_sse("".join(a.stream_approve(t4, ap["approval_id"], "reject")))
    r = a.audit.for_run(ev[0][1]["run_id"])
    assert [(x["approval_status"], x["ok"], x["error_code"], x["tier"]) for x in r] == [("rejected", False, "REJECTED", 3)]
    assert (workspace / "a.txt").exists()


def test_audit_failed_tool_gets_error_code_and_is_append_only(container, workspace):
    c, a = container, container.agent
    script(c, [("read_text_file", {"path": "../outside.txt"})], "Could not.")
    t = a.create_thread()["thread_id"]
    run(c, t, "read the file outside")
    row = a.audit.query(ok=False)["items"][0]
    assert row["ok"] is False and row["error_code"] in ("SANDBOX_VIOLATION", "NOT_FOUND", "TOOL_FAILED")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        c.db.execute("UPDATE audit_log SET summary='tampered'")


def test_audit_query_export_and_retention(client, workspace):
    a = client.container.agent.audit
    a.record(tool="excel_inspect", source="skill", tier=1, paths=["C:/w/a.xlsx"], summary="Inspected 3 sheets")
    a.record(tool="delete_path", source="schedule", tier=3, approval_status="approved", paths=["old.txt"],
             summary="=HYPERLINK(\"http://x\")")
    a.record(tool="outlook_send", source="hot_folder", tier=3, ok=False, error_code="TIMEOUT", summary="Timed out ₹")
    old = a.record(tool="list_dir", source="chat", tier=1, summary="ancient")
    client.container.db.conn.execute("DROP TRIGGER audit_log_append_only")  # simulate an old row (test only)
    client.container.db.execute("UPDATE audit_log SET created_at='2001-01-01T00:00:00.000+00:00' WHERE id=?", (old,))
    r = client.get("/api/audit", params={"source": "schedule"}).json()
    assert r["total"] == 1 and r["items"][0]["tool"] == "delete_path" and "delete_path" in r["tools"]
    assert client.get("/api/audit", params={"ok": "false"}).json()["items"][0]["error_code"] == "TIMEOUT"
    assert client.get("/api/audit", params={"q": "sheets"}).json()["total"] == 1
    assert client.get("/api/audit", params={"q": "a.xlsx"}).json()["total"] == 1
    assert client.get("/api/audit", params={"tier": 3}).json()["total"] == 2
    assert client.get("/api/audit", params={"from": "2020-01-01", "to": "2999-01-01"}).json()["total"] == 3
    assert client.get("/api/audit", params={"q": "100%_"}).json()["total"] == 0  # LIKE wildcards escaped
    # CSV: BOM, header, formula neutralised, UTF-8 kept
    res = client.get("/api/audit/export", params={"format": "csv"})
    assert res.headers["content-type"].startswith("text/csv") and "attachment" in res.headers["content-disposition"]
    text = res.content.decode("utf-8")
    assert text.startswith("\ufeff")
    rows = list(csv.DictReader(io.StringIO(text[1:])))
    assert {r["tool"] for r in rows} >= {"excel_inspect", "delete_path", "outlook_send"}
    assert next(r for r in rows if r["tool"] == "delete_path")["summary"].startswith("'=")
    assert next(r for r in rows if r["tool"] == "outlook_send")["summary"] == "Timed out ₹"
    js = client.get("/api/audit/export", params={"format": "json", "source": "skill"}).json()
    assert [x["tool"] for x in js] == ["excel_inspect"] and js[0]["target_paths"] == ["C:/w/a.xlsx"]
    assert client.get("/api/audit/export", params={"format": "xml"}).status_code == 422
    # retention: the 2001 row goes, recent ones stay; the setting is validated
    assert a.prune() == 1 and a.query()["total"] == 3
    assert client.patch("/api/settings", json={"audit": {"retention_days": 0}}).status_code == 422
    assert client.patch("/api/settings", json={"audit": {"retention_days": "30"}}).json()["audit"]["retention_days"] == 30


def test_audit_pii_guard_actions(container, workspace):
    c, a = container, container.agent
    c.settings.update({"llm": {"mode": "cloud"}, "pii": {"mode": "warn"}})
    script(c, "Noted.")
    t = a.create_thread()["thread_id"]
    ev = run(c, t, "My PAN is ABCPE1234F")
    assert "pii.review" in [e for e, _ in ev]
    assert a.audit.query(tool="pii_guard")["total"] == 0  # nothing decided yet
    script(c, "Noted.")
    run(c, t, "My PAN is ABCPE1234F", pii_decision="send")
    row = a.audit.query(tool="pii_guard")["items"][0]
    assert row["approval_status"] == "approved" and "PAN" in row["summary"] and "ABCPE1234F" not in row["summary"]
    c.settings.update({"pii": {"mode": "auto_mask"}})
    script(c, "Noted.")
    t2 = a.create_thread()["thread_id"]
    run(c, t2, "Card 4111 1111 1111 1111")
    auto = [r for r in a.audit.query(tool="pii_guard")["items"] if r["approval_status"] == "auto"]
    assert auto and "Card" in auto[0]["summary"] and "4111" not in auto[0]["summary"]


def test_quick_prompt_source(client, workspace):
    c = client.container
    script(c, [("list_dir", {"path": "."})], "Done.")
    r = client.post("/api/chat/stream", json={"message": "list files", "source": "quick_prompt"})
    run_id = parse_sse(r.text)[0][1]["run_id"]
    assert c.agent.audit.for_run(run_id)[0]["source"] == "quick_prompt"


# ---------------------------------------------------------------------------
# run metrics, Run Inspector, JSON-line logs
# ---------------------------------------------------------------------------
def test_run_metrics_and_inspector(client, workspace):
    c = client.container
    (workspace / "a.txt").write_text("x")
    script(c, [("list_dir", {"path": "."})], [("read_text_file", {"path": "nope.txt"})], [("read_text_file", {"path": "a.txt"})],
           "Read it.")
    t = c.agent.create_thread()["thread_id"]
    run_id = run(c, t, "read a file")[0][1]["run_id"]
    m = c.agent.metrics.get(run_id)
    assert m["status"] == "completed" and m["tool_calls_count"] == 3 and m["retries_count"] == 1
    assert m["total_ms"] >= 0 and m["peak_ram_mb"] > 0 and m["completion_tokens"]
    d = client.get(f"/api/diagnostics/runs/{run_id}").json()
    evs = [e["event"] for e in d["timeline"]]
    assert evs[0] == "run.started" and evs[-1] == "run.finished" and evs.count("tool.result") == 3
    assert [x["tool"] for x in d["tools"]] == ["list_dir", "read_text_file", "read_text_file"]
    assert all(x["latency_ms"] is not None for x in d["tools"]) and d["tools"][1]["ok"] is False
    assert len(d["audit"]) == 3
    assert client.get("/api/diagnostics/runs").json()[0]["run_id"] == run_id
    assert client.get("/api/diagnostics/runs/run_nope").status_code == 404
    st = client.get("/api/diagnostics/stats").json()
    assert st["runs_total"] >= 1 and st["backend_ram_mb"] > 0 and st["uptime_s"] >= 0


def test_run_metrics_paused_and_error(container, workspace):
    c, a = container, container.agent
    (workspace / "x.txt").write_text("x")
    script(c, [("delete_path", {"path": "x.txt"})])
    t = a.create_thread()["thread_id"]
    rid = run(c, t, "delete x.txt")[0][1]["run_id"]
    assert a.metrics.get(rid)["status"] == "paused"

    class Boom(ScriptedChatModel):
        def _generate(self, *args, **kw):
            raise RuntimeError("engine crashed")

    a.llm_override = lambda: Boom(script=[], calls=[])
    t2 = a.create_thread()["thread_id"]
    ev = run(c, t2, "hi")
    assert ev[-1][0] == "error"
    m = a.metrics.get(ev[0][1]["run_id"])
    assert m["status"] == "error" and "engine crashed" in m["error_trace"]


def test_jsonl_log_lines(tmp_path):
    from core.observability import JsonLineFormatter, event, setup_jsonl

    h = setup_jsonl(tmp_path)
    try:
        assert setup_jsonl(tmp_path) is h  # added once
        assert h.maxBytes == 5 * 1024 * 1024 and h.backupCount == 5
        event("tool finished", run_id="run_1", thread_id="t1", tool="excel_inspect", latency_ms=42)
        logging.getLogger("x").warning("plain line", extra={"run_id": "run_2", "error_code": "TIMEOUT"})
        h.flush()
        lines = [json.loads(x) for x in (tmp_path / "backend.jsonl").read_text(encoding="utf-8").splitlines()]
        a = next(x for x in lines if x["msg"] == "tool finished")
        assert (a["run_id"], a["tool"], a["latency_ms"], a["level"]) == ("run_1", "excel_inspect", 42, "INFO")
        b = next(x for x in lines if x["msg"] == "plain line")
        assert b["error_code"] == "TIMEOUT" and b["run_id"] == "run_2"
        try:
            raise ValueError("boom")
        except ValueError:
            rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, __import__("sys").exc_info())
            assert "ValueError: boom" in json.loads(JsonLineFormatter().format(rec))["exc"]
    finally:
        logging.getLogger().removeHandler(h)
        h.close()


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------
def test_doctor_report_shape_and_speed(client):
    r = client.get("/api/diagnostics/doctor").json()
    ids = [x["id"] for x in r["checks"]]
    assert ids == ["llama_engine", "model_ram_fit", "model_integrity", "db_health", "workspaces", "outlook_com",
                   "disk_space"]
    assert all(x["status"] in ("ok", "warn", "fail") and x["message"] for x in r["checks"])
    assert r["elapsed_ms"] < 3000 and r["status"] in ("ok", "warn", "fail")


def test_doctor_partial_downloads_and_fix(client):
    c = client.container
    md = c.settings.models_dir()
    (md / "old-model.gguf.part").write_bytes(b"x" * 1000)
    (md / "whisper").mkdir(exist_ok=True)
    (md / "whisper" / "base.bin.part").write_bytes(b"x")
    (md / "busy.gguf.part").write_bytes(b"y")
    c.models.downloads["dl_1"] = {"id": "dl_1", "file": "busy.gguf", "state": "downloading"}
    (md / "good.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    (md / "bad.gguf").write_bytes(b"<html>not a model")
    chk = c.doctor.check_model_integrity()
    assert chk["status"] == "fail" and "bad.gguf" in chk["message"]
    (md / "bad.gguf").unlink()
    chk = c.doctor.check_model_integrity()
    assert chk["status"] == "warn" and chk["fix_id"] == "clean_partial_downloads"
    assert sorted(chk["details"]["partial"]) == ["base.bin.part", "old-model.gguf.part"]
    r = client.post("/api/diagnostics/fix/clean_partial_downloads").json()
    assert r["ok"] and "2 unfinished" in r["message"]
    assert not (md / "old-model.gguf.part").exists() and (md / "busy.gguf.part").exists(), "active download kept"
    assert next(x for x in r["report"]["checks"] if x["id"] == "model_integrity")["status"] == "ok"
    assert client.post("/api/diagnostics/fix/rm_rf").status_code == 404


def test_doctor_stuck_runs_and_fix(client, workspace):
    c = client.container
    a = c.agent
    script(c, "Hi.")
    t = a.create_thread()["thread_id"]
    run(c, t, "hello")
    # simulate a crash right after the model asked for a tool: checkpoint says "tools_auto next", nothing running
    g = a._graph()
    call = {"id": "c1", "name": "list_dir", "args": {"path": "."}, "type": "tool_call"}
    g.update_state(a._config(t), {"messages": [AIMessage(content="", tool_calls=[call])],
                                  "pending": [{"id": "c1", "name": "list_dir", "args": {"path": "."}, "tier": 1,
                                               "risk": "read"}]}, as_node="agent")
    assert g.get_state(a._config(t)).next == ("tools_auto",)
    c.db.execute("INSERT INTO schedules (id, name, skill_id, cron_or_preset, last_status) VALUES ('s1','S','x','daily','running')")
    chk = c.doctor.check_db_health()
    assert chk["status"] == "warn" and chk["fix_id"] == "clear_stuck_runs"
    assert chk["details"] == {"threads": 1, "schedules": 1, "hot_folders": 0, "email_triggers": 0}
    # a thread waiting for approval is not stuck
    (workspace / "x.txt").write_text("x")
    script(c, [("delete_path", {"path": "x.txt"})])
    t2 = a.create_thread()["thread_id"]
    run(c, t2, "delete x.txt")
    assert c.doctor.stuck_runs()["threads"] == [t]
    r = client.post("/api/diagnostics/fix/clear_stuck_runs").json()
    assert "Cleared 2" in r["message"]
    assert not g.get_state(a._config(t)).next
    assert c.db.one("SELECT last_status FROM schedules WHERE id='s1'")["last_status"] == "failed: interrupted"
    assert c.doctor.check_db_health()["status"] == "ok"
    # the chat works again
    script(c, "Back.")
    assert run(c, t, "are you there?")[-1][0] == "run.completed"


def test_doctor_engine_ram_disk_workspace_checks(client, tmp_path, workspace):
    c = client.container
    d = c.doctor
    # engine: missing binary in local mode fails; a stale pid file warns with restart_llama
    assert d.check_llama_engine()["status"] == "fail"
    (c.data_path / "llama.pid").write_text("999999\n/x/llama-server")
    c.settings.update({"llm": {"mode": "cloud"}})
    chk = d.check_llama_engine()
    assert chk["status"] == "warn" and chk["fix_id"] == "restart_llama"
    assert "stale" in client.post("/api/diagnostics/fix/restart_llama").json()["message"]
    assert not (c.data_path / "llama.pid").exists()
    c.settings.update({"llm": {"mode": "local"}})
    # RAM fit: a 4.4 GB model on an 8 GB PC warns and offers lower_ctx_size
    md = c.settings.models_dir()
    big = md / "qwen-7b.gguf"
    with open(big, "wb") as f:
        f.write(b"GGUF")
        f.truncate(int(4.4 * 1024 ** 3))  # sparse
    c.settings.update({"llm": {"local": {"model_file": big.name, "ctx_size": 16384}}})
    chk = d.check_model_ram_fit(ram_bytes=8 * 1024 ** 3)
    assert chk["status"] == "warn" and chk["fix_id"] == "lower_ctx_size" and "7B" in chk["message"]
    assert d.check_model_ram_fit(ram_bytes=4 * 1024 ** 3)["status"] == "fail"
    assert d.check_model_ram_fit(ram_bytes=64 * 1024 ** 3)["status"] == "ok"
    assert "4096" in client.post("/api/diagnostics/fix/lower_ctx_size").json()["message"]
    assert c.settings.get("llm.local.ctx_size") == 4096
    big.unlink()
    # disk: low free space fails
    assert d.check_disk_space(free_bytes=200 * 1024 ** 2)["status"] == "fail"
    assert d.check_disk_space()["status"] in ("ok", "warn")
    # workspaces: a missing folder fails
    assert d.check_workspaces()["status"] == "ok"
    c.settings.add_workspace(str(tmp_path / "gone"), "Gone", "local")
    chk = d.check_workspaces()
    assert chk["status"] == "fail" and "Gone" in chk["message"]
    assert d.check_outlook_com()["status"] in ("ok", "warn")


def test_doctor_prune_old_backups_fix(client, workspace):
    c = client.container
    c.db.execute("INSERT INTO operations (op_id, tool, tier, summary, created_at, status) VALUES "
                 "('op_old','write_text',2,'x','2001-01-01T00:00:00+00:00','done')")
    chk = c.doctor.check_disk_space()
    assert chk["status"] == "warn" and chk["fix_id"] == "prune_old_backups"
    client.post("/api/diagnostics/fix/prune_old_backups")
    assert c.db.one("SELECT 1 AS x FROM operations WHERE op_id='op_old'") is None


def test_doctor_times_out_slow_checks(container, monkeypatch):
    import time as _t

    d = container.doctor
    monkeypatch.setattr(d, "check_outlook_com", lambda: _t.sleep(5) or {})
    t0 = _t.perf_counter()
    r = d.run(budget_s=0.8)
    assert _t.perf_counter() - t0 < 2
    assert next(x for x in r["checks"] if x["id"] == "outlook_com")["status"] == "warn"


# ---------------------------------------------------------------------------
# support bundle
# ---------------------------------------------------------------------------
def test_redaction():
    from core.support_bundle import redact, sanitize

    t = redact(r"Opened C:\Users\priya.sharma\OneDrive\Q3.xlsx and /home/arun/x.pdf; mail priya@acme.com "
               "PAN ABCPE1234F card 4111 1111 1111 1111 Authorization: Bearer sk-abcdefghijklmnop "
               "key hf_abcdefghijklmnopqrs", ["priya.sharma"])
    for leak in ("priya", "arun", "acme.com", "ABCPE1234F", "4111", "sk-abcdefghijklmnop", "hf_abcdefgh"):
        assert leak not in t, leak
    assert r"C:\Users\<USER>\OneDrive" in t and "<EMAIL>" in t and "<PAN>" in t
    s = sanitize({"secrets": {"openai": "AQAAAN..."}, "llm": {"cloud": {"api_key": "sk-1", "provider": "openai"}},
                  "servers": [{"env": {"GITHUB_TOKEN": "ghp_x"}, "headers": {"Authorization": "x"}, "command": "npx"}],
                  "tool_schema_budget_tokens": 3600})
    assert s["secrets"] == {"openai": "<redacted>"} and s["llm"]["cloud"]["api_key"] == "<redacted>"
    assert s["llm"]["cloud"]["provider"] == "openai" and s["tool_schema_budget_tokens"] == 3600
    assert s["servers"][0]["env"] == {"GITHUB_TOKEN": "<redacted>"} and s["servers"][0]["command"] == "npx"


def test_support_bundle(client, tmp_path, monkeypatch):
    import core.support_bundle as sb
    from core.paths import logs_dir

    monkeypatch.setattr(sb.tempfile, "gettempdir", lambda: str(tmp_path / "tmp"))
    monkeypatch.setattr(sb, "user_names", lambda: ["priya.sharma"])
    c = client.container
    c.settings.set_api_key("openai", "sk-live-SECRETSECRET123")
    (c.data_path / "mcp_servers.json").write_text(json.dumps(
        {"servers": {"gh": {"command": "npx", "env": {"GITHUB_TOKEN": "ghp_supersecret123"}}}}))
    logs = logs_dir()
    (logs / "backend.jsonl").write_text("\n".join(
        [json.dumps({"msg": f"line {i}"}) for i in range(2500)] +
        [json.dumps({"msg": r"open C:\Users\priya.sharma\Desktop\pay.xlsx for priya@acme.com PAN ABCPE1234F"})]))
    (logs / "llama.log").write_text("loaded model\nAuthorization: Bearer sk-live-SECRETSECRET123\n")
    c.agent.audit.record(tool="outlook_send", ok=False, error_code="TIMEOUT", summary="send to priya@acme.com failed")
    r = client.post("/api/diagnostics/support-bundle")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    path = r.headers["X-Bundle-Path"]
    assert path.startswith(str(tmp_path / "tmp"))
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(zf.namelist())
    assert {"doctor.json", "system_info.json", "config_sanitized.json", "backend.jsonl", "llama.log",
            "audit_failed.json"} <= names
    blob = "\n".join(zf.read(n).decode("utf-8") for n in names)
    for leak in ("SECRETSECRET", "ghp_supersecret", "priya", "acme.com", "ABCPE1234F"):
        assert leak not in blob, leak
    assert len(zf.read("backend.jsonl").decode().splitlines()) == 2000
    assert json.loads(zf.read("doctor.json"))["checks"]
    assert json.loads(zf.read("audit_failed.json"))[0]["error_code"] == "TIMEOUT"
    cfg = json.loads(zf.read("config_sanitized.json"))
    assert cfg["secrets"]["openai"] == "<redacted>" and cfg["mcp_servers"]["servers"]["gh"]["env"]["GITHUB_TOKEN"] == "<redacted>"


def test_error_codes():
    from core.audit import error_code_for

    assert error_code_for("Blocked: File not found: C:/w/x.txt") == "NOT_FOUND"
    assert error_code_for("Blocked: Path is outside the approved folders: C:/Windows") == "SANDBOX_VIOLATION"
    assert error_code_for("Rejected by you") == "REJECTED"
    assert error_code_for("Permission denied (is the file open in another program?): a.xlsx") == "PERMISSION_DENIED"
    assert error_code_for("Unknown tool 'x'. Use only the tools provided.") == "UNKNOWN_TOOL"
    assert error_code_for("Outlook timed out") == "TIMEOUT"
    assert error_code_for("excel_transform failed: KeyError: 'Region'") == "TOOL_FAILED"
