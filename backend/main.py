"""Star Desk backend entry point.

    python main.py --port 8765          # dev (set COWORK_DEV=1 to use <repo>/.devdata)
    cowork-backend.exe --port 51234     # packaged sidecar (started by Electron)
    cowork-backend.exe --self-test      # verify the frozen bundle (SPEC §11.1)
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

# make top-level packages importable when run as a script
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.paths import logs_dir  # noqa: E402
from security.secrets import RedactFilter  # noqa: E402


def setup_logging(verbose: bool = False) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(logs_dir() / "backend.log", maxBytes=5 * 1024 * 1024, backupCount=5,
                                              encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(RedactFilter())
    root.addHandler(fh)
    # structured twin for diagnostics (SPEC §24.2): backend.jsonl, 5 × 5 MB
    from core.observability import setup_jsonl

    setup_jsonl(logs_dir()).addFilter(RedactFilter())
    if sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        sh.addFilter(RedactFilter())
        root.addHandler(sh)
    for noisy in ("httpx", "httpcore", "openai", "pdfminer", "RapidOCR"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def watch_parent(container) -> None:
    """Exit when the Electron parent process disappears (no orphaned sidecars)."""
    pid = os.environ.get("COWORK_PARENT_PID")
    if not pid:
        return
    import psutil

    def loop():
        while True:
            time.sleep(2)
            if not psutil.pid_exists(int(pid)):
                logging.getLogger(__name__).warning("Parent process %s gone — shutting down", pid)
                try:
                    container.llama.stop()
                finally:
                    os._exit(0)

    threading.Thread(target=loop, name="parent-watch", daemon=True).start()


def kill_children_with_me() -> None:
    """Windows: put the backend in a kill-on-close Job Object, so MCP servers (and anything else it starts)
    die with it even if it crashes (SPEC §16.3)."""
    if sys.platform != "win32":
        return
    try:  # pragma: no cover - windows only
        import win32api  # type: ignore
        import win32job  # type: ignore

        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        globals()["_JOB"] = job  # keep the handle open for the life of the process
    except Exception:
        logging.getLogger(__name__).warning("could not create the backend job object", exc_info=True)


def self_test() -> int:
    """Exercise every heavy dependency inside the (frozen) bundle."""
    results: dict[str, str] = {}
    tmp = Path(tempfile.mkdtemp(prefix="cowork-selftest-"))
    os.environ["COWORK_DATA_DIR"] = str(tmp / "appdata")  # snapshots etc. stay out of the real data folder
    try:
        # this PC's Group Policy (SPEC §35.2) must parse cleanly; the checks below then run without it
        from core import policy as _live_policy

        _lp = _live_policy.load()
        print(f"policy: {_lp.source or 'none'} locked={','.join(sorted(_lp.values))}", file=sys.stderr)
        results["policy_live"] = "ok" if not _lp.problems else f"failed: {_lp.problems}"
        _empty_policy = tmp / "no-policy.json"
        _empty_policy.write_text("{}", encoding="utf-8")
        _saved_policy_env = os.environ.get("COWORK_POLICY_FILE")
        os.environ["COWORK_POLICY_FILE"] = str(_empty_policy)  # an empty policy file also hides the registry
        from core.db import Database
        from core.settings import Settings
        from security.backup import BackupService
        from security.sandbox import Sandbox
        from tools.base import ToolContext, classify_call, execute_call, load_all_tools

        load_all_tools()
        settings = Settings(tmp / "config.json")
        sandbox = Sandbox([str(tmp)])
        ctx = ToolContext(sandbox=sandbox, backup=BackupService(Database(tmp / "t.db"), sandbox), settings=settings)

        r = execute_call(ctx, "excel_write_table", {"path": str(tmp / "t.xlsx"), "columns": ["Item", "Amount"],
                                                    "rows": [["A", 1.5], ["B", 2]]})
        results["excel"] = "ok" if r.ok else r.summary
        r = execute_call(ctx, "excel_transform", {"path": str(tmp / "t.xlsx"), "ops": [{"op": "total_row"}]})
        results["pandas"] = "ok" if r.ok else r.summary
        r = execute_call(ctx, "pdf_create_report", {"output_path": str(tmp / "r.pdf"), "title": "Self test",
                                                    "content": "# Totals\n\nINVOICE TOTAL 1234\n\n| a | b |\n|---|---|\n| 1 | 2 |"})
        results["reportlab"] = "ok" if r.ok else r.summary
        r = execute_call(ctx, "pdf_extract_tables", {"path": str(tmp / "r.pdf")})
        results["pdfplumber"] = "ok" if r.ok else r.summary
        # OCR: render the PDF to an image and read it back
        from tools import pdfkit

        with pdfkit.open_pdf(tmp / "r.pdf") as d:
            pdfkit.render(d[0], 150).save(str(tmp / "page.png"))
        r = execute_call(ctx, "pdf_extract_text", {"path": str(tmp / "page.png")})
        results["ocr"] = "ok" if r.ok and "1234" in (r.data or {}).get("text", "") else f"failed: {r.summary}"
        # Word: create → fill a template → read back
        r = execute_call(ctx, "word_create", {"output_path": str(tmp / "letter.docx"), "title": "NOC",
                                              "content": "Dear {{name}},\n\n| Item | Qty |\n|---|---|\n| A | 1 |"})
        ok = r.ok
        if ok:
            r = execute_call(ctx, "word_fill_template", {"template_path": str(tmp / "letter.docx"),
                                                         "output_path": str(tmp / "letter_filled.docx"),
                                                         "values": {"name": "Self Test"}})
            ok = r.ok and r.data["filled"] == ["name"]
        if ok:
            r = execute_call(ctx, "word_read", {"path": str(tmp / "letter_filled.docx")})
            ok = r.ok and "Dear Self Test," in str(r.data)
        results["word"] = "ok" if ok else f"failed: {r.summary}"
        # PowerPoint: create → read back
        r = execute_call(ctx, "ppt_create", {"output_path": str(tmp / "deck.pptx"), "title": "Self test",
                                             "slides": [{"title": "Totals", "bullets": ["one", "two"]},
                                                        {"title": "Table", "table": {"columns": ["a"], "rows": [[1]]}}]})
        if r.ok:
            r = execute_call(ctx, "ppt_read", {"path": str(tmp / "deck.pptx")})
        results["powerpoint"] = "ok" if r.ok and r.data["count"] == 3 else f"failed: {r.summary}"
        # Zip: create → extract, and a zip-slip archive must be refused
        import zipfile

        r = execute_call(ctx, "zip_create", {"paths": [str(tmp / "deck.pptx"), str(tmp / "letter.docx")],
                                             "output_path": str(tmp / "bundle.zip")})
        if r.ok:
            r = execute_call(ctx, "zip_extract", {"path": str(tmp / "bundle.zip")})
        ok = r.ok and (tmp / "bundle" / "deck.pptx").exists()
        with zipfile.ZipFile(tmp / "evil.zip", "w") as zf:
            zf.writestr("../escaped.txt", "x")
        bad = execute_call(ctx, "zip_extract", {"path": str(tmp / "evil.zip")})
        ok = ok and not bad.ok and not (tmp.parent / "escaped.txt").exists()
        results["zip"] = "ok" if ok else f"failed: {r.summary} / {bad.summary}"
        # Live Office (SPEC §18) against the simulated Office apps: detect, edit, formula overwrite → Tier 3
        from devtools import fake_office
        from tools import office_live

        office_live.set_bridge(office_live.OfficeBridge(
            get_active=fake_office.make_get_active(fake_office.demo_desktop(tmp)), foreground=lambda: "excel"))
        act = office_live.active_context()
        r = execute_call(ctx, "excel_live_edit", {"operations": [{"op": "formula", "range": "F2:F5",
                                                                  "formula": "=C2-D2"}]})
        tier = classify_call(ctx, "c", "excel_live_edit",
                             {"operations": [{"op": "write", "range": "F2", "values": [[1]]}]}).tier
        ok = act["label"] == "Q3_Tracker.xlsx (Sheet1)" and r.ok and tier == 3
        results["office_live"] = "ok" if ok else f"failed: {act.get('label')} / {r.summary} / tier {tier}"
        office_live.set_bridge(office_live.OfficeBridge())
        # MCP client (SPEC §16): start this very executable as a stdio MCP server and call a tool
        from tools import mcp_client

        cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, str(Path(__file__).resolve())]
        mgr = mcp_client.McpManager(tmp / "mcp_servers.json", tmp / "logs")
        try:
            mgr.save_config_text(json.dumps({"servers": [{"id": "selftest", "command": cmd[0],
                                                          "args": cmd[1:] + ["--mcp-echo-server"],
                                                          "default_tier": 1, "timeout_seconds": 60}]}))
            st = mgr.wait_ready("selftest", 90)
            r = execute_call(ctx, "mcp_selftest__echo", {"text": "ping"}) if st.state == "ready" else None
            ok = r is not None and r.ok and "echo: ping" in r.summary
            results["mcp"] = "ok" if ok else f"failed: {st.state} {st.error} {st.public()['stderr_tail']}"
        finally:
            mgr.shutdown()
        # Skills / playbooks + workspace memory (SPEC §15.7/§15.8)
        from core.memory import MemoryStore
        from core.skills import SkillStore, render

        sk_store = SkillStore(tmp / "skills")
        added = sk_store.install_builtins()
        msg = render(sk_store.skill("invoice-pdfs-to-excel"), {})
        ok = len(added) == 6 and 'Run the playbook "Invoice PDFs' in msg and "1. " in msg
        results["skills"] = "ok" if ok else f"failed: {added} / {msg[:120]}"
        mem = MemoryStore(tmp / "memory")
        mem.put(str(tmp), "Sign emails as the finance team.")
        notes = mem.prompt_notes([{"path": str(tmp), "label": "Self-test"}])
        results["memory"] = "ok" if notes == "[Self-test]\nSign emails as the finance team." else f"failed: {notes!r}"
        # Scheduler (SPEC §20.1): presets parse and the next run lands where expected
        from datetime import datetime, timedelta, timezone

        from core.scheduler import parse_when

        ist = timezone(timedelta(hours=5, minutes=30))
        nxt = parse_when("Every Friday at 17:00").next_after(datetime(2026, 12, 14, 8, 0, tzinfo=ist))  # a Monday
        cron = parse_when("30 9 1 * *").next_after(datetime(2026, 12, 14, 8, 0, tzinfo=ist))
        ok = nxt == datetime(2026, 12, 18, 17, 0, tzinfo=ist) and cron == datetime(2027, 1, 1, 9, 30, tzinfo=ist)
        results["scheduler"] = "ok" if ok else f"failed: {nxt} / {cron}"
        # Backups live under the app's history folder, not inside the workspace (SPEC §20.6)
        ws = tmp / "ws"
        ws.mkdir()
        (ws / "a.txt").write_text("v1")
        hist = tmp / "appdata" / "history"
        bsb = Sandbox([str(ws)])
        bk = BackupService(Database(tmp / "b.db"), bsb, history_root=hist)
        bctx = ToolContext(sandbox=bsb, backup=bk, settings=settings)
        r = execute_call(bctx, "write_text_file", {"path": str(ws / "a.txt"), "content": "v2"})
        ok = r.ok and any(hist.rglob("*")) and not (ws / ".cowork_history").exists()
        results["backup_location"] = "ok" if ok else f"failed: {r.summary}"
        # Batch folder processor (SPEC §21.1): two files, one JSON call each, one table out
        from langchain_core.messages import AIMessage

        class _Llm:
            def invoke(self, msgs):
                name = msgs[1].content.split("File: ", 1)[1].split("\n", 1)[0]
                return AIMessage(content=json.dumps({"Name": name, "Pages": 1}))

        bdir = tmp / "batch"
        bdir.mkdir()
        for nm in ("a", "b"):
            execute_call(ctx, "word_create", {"output_path": str(bdir / f"{nm}.docx"), "title": nm, "content": "x"})
        ctx.extras["llm"] = lambda: _Llm()
        r = execute_call(ctx, "batch_process_folder", {"folder_path": str(bdir), "glob_pattern": "*.docx",
                                                       "instruction": "name", "output_schema": ["Name", "Pages"],
                                                       "output_path": str(tmp / "batch.xlsx")})
        results["batch"] = "ok" if r.ok and "2 OK" in r.summary else f"failed: {r.summary}"
        # Offline RAG (SPEC §21.2): index → semantic search (the bundled ONNX model when it is required)
        from core import rag as rag_mod

        ws_rag = tmp / "ragws"
        ws_rag.mkdir()
        (ws_rag / "policy.txt").write_text("Employees may work from home two days a week.", encoding="utf-8")
        (ws_rag / "travel.txt").write_text("Book economy flights for trips under six hours.", encoding="utf-8")
        rsettings = Settings(tmp / "rag_config.json")
        ws_entry = rsettings.add_workspace(str(ws_rag), "rag", "local")
        rsettings.update({"rag": {"workspaces": [ws_entry["id"]]}})
        need_model = os.environ.get("STARDESK_REQUIRE_EMBED_MODEL") == "1"
        ix = rag_mod.RagIndex(Database(tmp / "rag.db"), rsettings)
        st = ix.index_workspace(ws_entry["id"])
        hits = ix.search("remote work rules", 1)
        emb = ix.embedder.name
        ok = st.state == "done" and hits and hits[0]["file"] == "policy.txt" and (emb != "hash-v1" or not need_model)
        results["rag"] = "ok" if ok else f"failed: {st.state} {hits[:1]} embedder={emb}"
        print(f"rag embedder: {emb}", file=sys.stderr)
        # Cloud-mode PII guard (SPEC §22.1): detect → reversible mask → the cloud model only sees placeholders
        from langchain_core.messages import HumanMessage

        from security import pii_guard as pii

        sample = "PAN ABCPE1234F, Aadhaar 2341 2341 2346, card 4111 1111 1111 1111, call 9876543210."
        cats = {f.category for f in pii.detect(sample)}
        vault = pii.Vault()
        masked = pii.mask(sample, vault).text
        seen: list = []

        class _Cloud:
            def invoke(self, msgs, config=None):
                seen.append(msgs[0].content)
                return AIMessage(content="Noted [PAN_1].")

        reply = pii.GuardedModel(_Cloud(), pii.Guard(vault)).invoke([HumanMessage(sample)])
        ok = cats == {"PAN", "AADHAAR", "CARD", "PHONE"} and "ABCPE1234F" not in masked \
            and vault.unmask(masked) == sample and seen == [masked] and reply.content == "Noted ABCPE1234F."
        results["pii"] = "ok" if ok else f"failed: {cats} / {masked} / {seen} / {reply.content}"
        # Offline audio (SPEC §22.2): engine + decoder bundled; without a Whisper model the tool explains what to do
        import wave

        import faster_whisper  # noqa: F401
        from faster_whisper.audio import decode_audio

        wav = tmp / "selftest.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 16000)
        samples = decode_audio(str(wav))
        from tools import audio as audio_mod

        r = execute_call(ctx, "audio_transcribe", {"path": str(wav)})
        model_dir = audio_mod.active_speech_model(settings)
        ok = len(samples) == 16000 and (model_dir is not None or (not r.ok and "Settings → Models" in r.summary))
        results["audio"] = "ok" if ok else f"failed: {len(samples)} samples / {r.summary}"
        # Hot folders (SPEC §23.1): ignore lock/temp files, debounce, wait for unlock, trigger once
        from core.hot_folders import HotFolders, is_ignored

        hdb = Database(tmp / "hot.db")
        hws = tmp / "hotws"
        (hws / "In").mkdir(parents=True)
        hsettings = Settings(tmp / "hot_config.json")
        hsettings.add_workspace(str(hws), "hot", "local")
        hm = HotFolders(hdb, hsettings, lambda rule, path: (None, "ok", ""))
        fired: list = []
        hm._start = lambda rule, path: fired.append(Path(path).name)
        hm.lock_check = lambda p: False
        hr = hm.create({"name": "In", "folder_path": str(hws / "In"), "glob_pattern": "*.pdf", "skill_id": "x"})
        (hws / "In" / "a.pdf").write_bytes(b"%PDF")
        hm.feed(hr, str(hws / "In" / "a.pdf"), now=0)
        hm.feed(hr, str(hws / "In" / "~$a.pdf"), now=0)
        hm.process_due(now=3.5)  # first check records the size
        hm.process_due(now=10)
        ok = fired == ["a.pdf"] and is_ignored("x.tmp") and is_ignored("~$x.docx")
        results["hot_folders"] = "ok" if ok else f"failed: {fired}"
        import watchdog.observers  # noqa: F401  (bundled file watcher)
        # Document diff (SPEC §23.2): two .docx versions → changed clauses + redline runs
        import docx as _docx

        def _mk(p, paras):
            dd = _docx.Document()
            for t in paras:
                dd.add_paragraph(t)
            dd.save(p)
            return p

        dold = _mk(tmp / "v1.docx", ["1. Pay within 30 days.", "2. Notice is 60 days.", "3. Liability is capped at fees paid."])
        dnew = _mk(tmp / "v2.docx", ["1. Pay within 45 days.", "2. Notice is 60 days.", "4. Either party may assign this agreement."])
        r = execute_call(ctx, "compare_documents", {"old_path": str(dold), "new_path": str(dnew),
                                                    "output_path": str(tmp / "redline.docx")})
        runs = [(rr.text, bool(rr.font.strike), bool(rr.font.underline))
                for pp in _docx.Document(str(tmp / "redline.docx")).paragraphs for rr in pp.runs] if r.ok else []
        c = r.data["counts"] if r.ok else {}
        ok = (r.ok and (c.get("modified"), c.get("added"), c.get("deleted")) == (1, 1, 1)
              and any("30" in t and s and not u for t, s, u in runs) and any("45" in t and u and not s for t, s, u in runs))
        results["diff"] = "ok" if ok else f"failed: {r.summary}"
        # Role packs (SPEC §23.3): export → import round trip; a pack with a program inside is refused
        import zipfile as _zip

        from core.errors import ValidationFailed as _VF
        from core.memory import MemoryStore as _Mem
        from core.packs import PackService

        psk = SkillStore(tmp / "pack_skills")
        psk.install_builtins()
        ps = PackService(psk, _Mem(tmp / "pack_mem"), Settings(tmp / "pack_config.json"), tmp / "packs", "1.8.0")
        exp = ps.export({"name": "Self test", "skill_ids": ["weekly-status-deck"]})
        psk.delete("weekly-status-deck")
        inst = ps.install(exp["path"])
        evil = tmp / "evil.stardesk-pack"
        with _zip.ZipFile(evil, "w") as zf:
            zf.writestr("manifest.json", '{"name": "x"}')
            zf.writestr("skills/run.exe", "MZ")
        try:
            ps.preview(str(evil))
            refused = False
        except _VF:
            refused = True
        ok = inst["skills"] == ["weekly-status-deck"] and refused
        results["packs"] = "ok" if ok else f"failed: {inst} refused={refused}"
        # v1.9 (SPEC §24): quick Doctor run, audit log + CSV export, support-bundle redaction
        from api.app import Container as _Container
        from core.support_bundle import redact as _redact

        dc = _Container(data=tmp / "doctor_app", start_llama=False)
        rep = dc.doctor.run()
        dc.agent.audit.record(tool="self_test", tier=1, paths=["C:/w/a.xlsx"], summary="=1+1")
        csv_bytes = dc.agent.audit.export("csv")[0].decode("utf-8")
        ok = len(rep["checks"]) == 7 and rep["elapsed_ms"] < 3000 and "self_test" in csv_bytes and "'=1+1" in csv_bytes
        results["doctor"] = "ok" if ok else f"failed: {[(x['id'], x['status']) for x in rep['checks']]}"
        red = _redact(r"C:\Users\jdoe\Desktop\a.xlsx jdoe@corp.com ABCPE1234F Bearer sk-abcdefghijkl")
        results["audit_redaction"] = "ok" if not any(x in red for x in ("jdoe", "corp.com", "ABCPE", "sk-abc")) \
            else f"failed: {red}"
        # live meeting recorder (SPEC §26): demo capture → aligned WAVs → [Me]/[Others] merged transcript
        from core.meeting_recorder import DemoBackend as _DemoAudio
        from tools import audio as _audio

        dc.meetings._factory = _DemoAudio
        ses = dc.meetings.start("self test")
        time.sleep(0.2)
        stopped = dc.meetings.stop()
        lens = sorted(Path(f).stat().st_size for f in stopped["files"])
        merged = _audio.format_meeting(_audio.merge_segments(
            [(0.0, 1.0, "Hello from me"), (3.0, 4.0, "Hello from the call")], [(3.0, 4.0, "Hello from the call")]))
        dc.skills.install_builtins()
        prep_ok = dc.skills.skill("meeting-recording-to-minutes").inputs[2]["name"] == "save_to"
        ok = (len(stopped["files"]) == 2 and lens[0] == lens[1] and ses["mode"] == "demo" and prep_ok
              and merged == "[00:00:00] [Me] Hello from me\n[00:00:03] [Others] Hello from the call")
        if sys.platform == "win32":
            import pyaudiowpatch  # noqa: F401  (WASAPI loopback bundled)
        results["meeting_recorder"] = "ok" if ok else f"failed: {stopped} {merged!r}"
        # deterministic flows (SPEC §27): a saved flow replays through the tool registry with zero LLM calls
        fws = tmp / "flow_ws"
        fws.mkdir(exist_ok=True)
        (fws / "in.txt").write_text("flow input", encoding="utf-8")
        dc.settings.add_workspace(str(fws.resolve()), "flows", "local")
        fl = dc.flows.save({"name": "Self test", "inputs": [{"name": "src", "default": "in.txt"}], "steps": [
            {"id": "r", "tool": "read_text_file", "args": {"path": str(fws / "{{input.src}}")}},
            {"id": "w", "tool": "write_text_file", "args": {"path": str(fws / "out.txt"),
                                                            "content": "{{steps.r.summary}}"}}]})
        _rid, fgen = dc.flow_runner.stream(fl["id"], {})
        ftext = "".join(fgen)
        from core import lowram as _lowram

        ok = ('"llm_calls": 0' in ftext and '"ok": true' in ftext and (fws / "out.txt").is_file()
              and dc.settings.get("llm.local.idle_unload_minutes") == 5 and "ocr" in _lowram._release)
        results["flows"] = "ok" if ok else f"failed: {ftext[-600:]}"
        # email triggers (SPEC §30): a simulated email matches, its attachment is saved, the run fires once
        from core.email_triggers import DemoMailSource as _DemoMail

        _mail_src = _DemoMail()
        (fws / "Mail").mkdir(exist_ok=True)
        _mail_runs: list = []
        dc.email.source, dc.email.sync_runs = (lambda: _mail_src), True
        dc.email.run_fn = lambda rule, m, files: (_mail_runs.append(files) or (None, "ok", "self test"))
        dc.email.started_at = dc.email.clock()
        _er = dc.email.create({"name": "Self test", "sender": "@example.com", "attachment_pattern": "*.xlsx",
                               "save_folder": str(fws / "Mail"), "skill_id": "excel-clean-and-summary"})
        _mail_src.inject("finance@example.com", "Tracker", "", ["Tracker.xlsx", "logo.png"])
        _first = dc.email.check()
        _again = dc.email.check()
        ok = (_first["run"] == 1 and _again["run"] == 0 and len(_mail_runs) == 1 and len(_mail_runs[0]) == 1
              and Path(_mail_runs[0][0]).is_file() and dc.email.get(_er["id"])["last_status"] == "ok")
        results["email_triggers"] = "ok" if ok else f"failed: {_first} {_again} {_mail_runs}"
        # projects, dictation, first run (SPEC §33)
        from core import dictation as _dict
        from core import first_run as _fr
        from core.db import Database as _DB
        from core.projects import ProjectStore as _PS

        _db = _DB(tmp / "projects.db")
        _ps = _PS(_db)
        _pr = _ps.create("Self-test", "Answer briefly.", "- a fact")
        _db.execute("INSERT INTO threads(thread_id,title,created_at,updated_at,project_id) VALUES (?,?,?,?,?)",
                    ("th_st", "t", "x", "x", _pr["id"]))
        _sg = _ps.suggest("th_st", "Reports are due on Fridays")
        _ps.decide(_sg["id"], "accept")
        _smp = _fr.create_sample(tmp / "sample")
        ok = ("Reports are due on Fridays" in _ps.get(_pr["id"])["memory"]
              and "Answer briefly." in _ps.prompt_block(_ps.for_thread("th_st"))
              and {"Sales Q3 2026.xlsx", "Team meeting notes.txt", "Supplier agreement.docx"} <= set(_smp["files"])
              and _dict.EXT_FOR["audio/webm"] == ".webm")
        results["projects_first_run"] = "ok" if ok else f"failed: {_smp}"
        # connected features (SPEC §34): off by default / offline-gated, web text extraction, outbound guard,
        # remote MCP config parsing — no network
        from core import online as _online
        from core.settings import Settings as _Settings
        from tools import connectors as _conn  # noqa: F401
        from tools import helpers as _helpers
        from tools import mcp_client as _mcpc
        from tools import web as _web

        _cs = _Settings(tmp / "connected.json")
        _off = not _online.feature_on("web", _cs) and not _helpers.enabled(_cs)
        _cs.update({"llm": {"mode": "cloud"}, "web": {"enabled": True}})
        _title, _text, _ = _web.html_to_text("<title>T</title><script>x()</script><p>Hello <b>world</b></p>")
        _rc, _ = _mcpc.parse_config('{"servers": [{"id": "r", "transport": "http", "url": "https://mcp.example/mcp"}]}')
        ok = (_off and _online.feature_on("web", _cs) and _title == "T" and _text == "Hello world"
              and _online.outbound_check("PAN ABCPE1234F") and _online.outbound_check("budget") is None
              and _rc and _rc[0].remote)
        results["connected"] = "ok" if ok else f"failed: {_text!r}"
        # enterprise (SPEC §35): a policy file locks settings; a signed update package round-trips; the quality set
        from core import policy as _policy
        from core import updates as _updates
        from quality import runner as _qrunner  # noqa: F401
        from quality import tasks as _qtasks

        _ps2 = _Settings(tmp / "policy-settings.json")
        _ps2.policy = _policy.parse({"AllowOnlineMode": 0, "AllowConnectedFeatures": 0}, "self-test")
        try:
            _ps2.update({"llm": {"mode": "cloud"}})
            _locked = False
        except _policy.PolicyLocked:
            _locked = True
        _pem, _pub = _updates.generate_keypair()
        _exe = tmp / "StarDesk Setup 99.0.0.exe"
        _exe.write_bytes(b"MZ self-test")
        _pkg = _updates.build_package(_exe, "99.0.0", tmp / "st.sdupdate", _pem)

        class _KS:
            def get(self, k, d=None):
                return [_pub] if k == "updates.public_keys" else d

        _chk = _updates.check(_pkg, _KS(), "1.0.0").public()
        ok = (_locked and _ps2.get("llm.mode") == "local" and _ps2.get("web.enabled") is False
              and _chk["signed"] and _chk["version"] == "99.0.0")
        results["policy_updates"] = "ok" if ok else f"failed: locked={_locked} {_chk}"
        _qd = tmp / "quality"
        for _t in _qtasks.TASKS:
            _qtasks.build(_t, _qd / _t.id)
        ok = len(_qtasks.TASKS) >= 50 and all(any((_qd / _t.id).iterdir()) or not _t.fixtures for _t in _qtasks.TASKS)
        results["quality_set"] = "ok" if ok else "failed"
        # team reporting (SPEC §36): a job report goes through the outbox into both Teams card kinds, no network
        import httpx as _httpx

        from core import team_report as _tr
        from core.db import Database as _Db

        _posts: list = []
        _tr.TRANSPORT = _httpx.MockTransport(lambda req: _posts.append(json.loads(req.content)) or _httpx.Response(200))
        try:
            _ts = _Settings(tmp / "team.json")
            _rep = _tr.TeamReporter(_Db(tmp / "team.db"), _ts, start=False)
            _ts.update({"team_report": {"enabled": True}})
            for _u in ("https://x.webhook.office.com/webhookb2/a/IncomingWebhook/b/c",
                       "https://prod-1.westeurope.logic.azure.com/workflows/a/triggers/manual/paths/invoke"):
                _rep.set_webhook(_u)
                _rep.report("schedule", "Self-test job", "failed", message="Invoices folder not found",
                            error_code="NOT_FOUND")
                _rep.report("chat", "never", "ok")
                _rep.flush(ignore_gap=True)
        finally:
            _tr.TRANSPORT = None
        ok = (len(_posts) == 2 and _posts[0].get("@type") == "MessageCard" and _posts[1].get("type") == "message"
              and "NOT_FOUND" in json.dumps(_posts) and "never" not in json.dumps(_posts))
        results["team_report"] = "ok" if ok else f"failed: {_posts}"
        # v2.7 (SPEC §38): web tables offline, Teams chat commands, desktop backend loads (uiautomation on Windows)
        from core import teams_chat as _tc
        from tools import desktop as _dk
        from tools import web as _web

        _tabs = _web.html_tables("<table><tr><th>No.</th><th>Circular</th></tr><tr><td>1</td><td><a href='/c/1.pdf'>"
                                 "KYC norms</a></td></tr></table>", "https://www.sebi.gov.in/x")
        ok = (len(_tabs) == 1 and _tabs[0]["columns"] == ["No.", "Circular"]
              and _tabs[0]["rows"][0][1] == "KYC norms <https://www.sebi.gov.in/c/1.pdf>")
        results["web_scrape"] = "ok" if ok else f"failed: {_tabs}"
        ok = (_tc.parse_command("star approve", "star") == ("approve", "")
              and _tc.parse_command("hello", "star") is None
              and _tc.parse_command("Summarise Q3", "") == ("ask", "Summarise Q3"))
        results["teams_chat"] = "ok" if ok else "failed"
        # v2.8 (SPEC §39): web tools refuse when the chat box's 🌐 Web is off; answer styles shape the prompt
        from agent.prompts import style_block as _sb
        from tools.base import ToolContext as _TC
        from tools.base import execute_call as _ex

        _r = _ex(_TC(sandbox=None, backup=None, settings=None, extras={"blocked_groups": ["web"]}),  # type: ignore[arg-type]
                 "web_search", {"query": "x"})
        ok = (not _r.ok and "Web search is off" in _r.summary and "SHORT" in _sb("short") and "DEEP DIVE" in _sb("deep")
              and _sb(None) == "" and _tc.request_options("web deep: x") == ("x", True, "deep"))
        results["chat_options"] = "ok" if ok else f"failed: {_r.summary}"
        try:
            _b = _dk.backend()
            _w = _b.windows()
            ok = isinstance(_w, list) and (_b.name == "uiautomation" if sys.platform == "win32"
                                           and os.environ.get("COWORK_DEMO_DESKTOP") != "1" else True)
            print(f"desktop: {_b.name} ({len(_w)} windows)", file=sys.stderr)
            results["desktop"] = "ok" if ok else f"failed: backend {_b.name}"
        except Exception as _e:
            results["desktop"] = f"failed: {_e}"
        # sandboxed code runner (SPEC §32): the frozen bundle runs itself in --run-script mode
        from tools import code_runner as _cr

        _out = fws / "py-out"
        _out.mkdir()
        _res = _cr.execute("import socket\ntry:\n    socket.getaddrinfo('example.com', 80)\n    print('NET')\n"
                           "except Exception:\n    print('offline')\n"
                           "pd.DataFrame({'a': [1, 2]}).plot(); plt.savefig('c.png'); print(np.arange(3).sum())",
                           [], _out, [str(fws)], {"timeout_seconds": 120, "memory_mb": 2048})
        _iso = _res.get("isolation", {})
        print("code runner isolation:", json.dumps(_iso), file=sys.stderr)
        ok = (_res.get("ok") and _res.get("stdout", "").split() == ["offline", "3"] and (_out / "c.png").exists()
              and _iso.get("guards") and (_iso.get("job_object") if sys.platform == "win32" else _iso.get("rlimits")))
        results["code_runner"] = "ok" if ok else f"failed: {_res}"
        # plan → do → check (SPEC §31): a two-step plan runs step by step, each step checked, no LLM needed here
        from agent import planning as _planning

        _pl = _planning.parse_plan("1. Read in.txt | read | in.txt\n2. Write out.xlsx | create | out.xlsx")
        _cl = _planning.make_checklist(_pl)
        _okfile = fws / "out.txt"
        _probs, _note = _planning.check_step(['{"ok": true, "summary": "x", "outputs": ["%s"]}' % _okfile.as_posix()])
        _bad, _ = _planning.check_step(['{"ok": false, "summary": "boom"}'])
        from core import deliverables as _deliv

        ok = (len(_cl) == 2 and _cl[1]["effect"] == "create" and not _probs and _note.startswith("checked")
              and _bad and _planning.is_multi_step("Clean it, then chart it, then email it")
              and callable(_deliv.thread_deliverables))
        results["plan_check"] = "ok" if ok else f"failed: {_cl} {_probs} {_bad}"
        # splash screen progress markers (SPEC §28)
        import contextlib
        import io

        from core import startup as _startup

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for _s in _startup.STEPS:
                _startup.step(_s)
        results["startup_markers"] = "ok" if buf.getvalue().split() == [x for s in _startup.STEPS
                                                                       for x in ("@@startup", s)] else "failed"
        dc.shutdown()
        dc.db.close()
        import langgraph  # noqa: F401
        import langchain_openai  # noqa: F401
        import fastembed  # noqa: F401  (v1.6 RAG: ONNX embedding runtime bundled)
        import send2trash  # noqa: F401
        import tokenizers  # noqa: F401
        import uvicorn  # noqa: F401

        results["imports"] = "ok"
        if sys.platform == "win32":
            import pythoncom  # noqa: F401
            import win32com.client  # noqa: F401

            results["pywin32"] = "ok"
    except Exception as e:  # pragma: no cover
        import traceback

        results["error"] = f"{e.__class__.__name__}: {e}\n{traceback.format_exc()}"
    finally:
        if "_saved_policy_env" in locals():
            if _saved_policy_env is None:
                os.environ.pop("COWORK_POLICY_FILE", None)
            else:
                os.environ["COWORK_POLICY_FILE"] = _saved_policy_env
    print(json.dumps(results, indent=2))
    return 0 if all(v == "ok" for v in results.values()) else 1


def run_quality(args) -> int:
    """Run the quality test set against the configured model and write .json + .html reports."""
    setup_logging(args.verbose)
    from api.app import VERSION, Container
    from llm import router as llm_router
    from quality import runner

    c = Container(start_llama=not args.no_llama)
    try:
        if not args.no_llama and c.settings.get("llm.mode") == "local":
            for _ in range(600):  # the model can take a while to load
                if c.llama.status().get("state") in ("ready", "error", "missing"):
                    break
                time.sleep(1)
        ids = [x.strip() for x in (args.tasks or "").split(",") if x.strip()] or None
        cats = [x.strip() for x in (args.categories or "").split(",") if x.strip()] or None

        def progress(i: int, n: int, title: str) -> None:
            print(f"[{i + 1}/{n}] {title}", file=sys.stderr, flush=True)

        rep = runner.run_suite(c.agent, c.settings, ids=ids, categories=cats,
                               model=llm_router.describe(c.settings, c.llama).get("model"), release=VERSION,
                               progress=progress)
        j, h = runner.write_report(rep, Path(args.out or "quality-report"))
        print(f"Score {rep['score']}% ({rep['passed']}/{rep['ran']}). Reports: {j} {h}")
        return 0
    finally:
        c.shutdown()


def main() -> int:
    ap = argparse.ArgumentParser(description="Star Desk backend")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--no-llama", action="store_true", help="Do not start llama-server (mock LLM)")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--mcp-echo-server", action="store_true", help=argparse.SUPPRESS)  # self-test helper
    ap.add_argument("--run-script", help=argparse.SUPPRESS)  # the sandboxed code runner's child (SPEC §32.1)
    ap.add_argument("--quality", action="store_true", help="Run the quality test set with the active model (SPEC §35.4)")
    ap.add_argument("--tasks", help="--quality: comma-separated task ids")
    ap.add_argument("--categories", help="--quality: comma-separated categories")
    ap.add_argument("--out", help="--quality: report path without extension (default: quality-report)")
    args = ap.parse_args()

    if args.run_script:
        from security.code_sandbox import child_main

        return child_main(args.run_script)

    if args.mcp_echo_server:
        from devtools import mcp_echo_server

        mcp_echo_server.app.run()
        return 0
    if args.self_test:
        return self_test()
    if args.quality:
        return run_quality(args)
    if args.host not in ("127.0.0.1", "localhost"):
        print("Refusing to bind to a non-loopback address", file=sys.stderr)
        return 2

    from core import startup

    startup.step("boot")
    if os.environ.get("COWORK_STARTUP_FAIL"):  # dev/tests only: exercise the splash error screen
        print("startup failure requested by COWORK_STARTUP_FAIL", file=sys.stderr)
        return 3
    setup_logging(args.verbose)
    kill_children_with_me()
    startup.test_delay()
    import uvicorn

    from api.app import Container, create_app

    startup.step("imports")
    startup.test_delay()
    container = Container(start_llama=not args.no_llama)
    startup.step("data")
    startup.test_delay()
    app = create_app(container)
    config = uvicorn.Config(app, host=args.host, port=args.port, log_level="warning", access_log=False,
                            log_config=None)
    server = uvicorn.Server(config)
    container.server = server
    watch_parent(container)
    logging.getLogger(__name__).info("Star Desk backend listening on http://%s:%s", args.host, args.port)
    server.run()
    container.llama.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
