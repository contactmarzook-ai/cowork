"""v1.7: cloud-mode PII guard, offline audio transcription, speech models, 6th skill (SPEC §22)."""
from __future__ import annotations

import functools
import json
import threading
import time
import wave
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from llm.mock import ScriptedChatModel
from security import pii_guard as pii
from tests.conftest import parse_sse
from tools.base import execute_call


def _aadhaar(prefix: str = "23412341234") -> str:
    return next(prefix + d for d in "0123456789" if pii.verhoeff_ok(prefix + d))


AADHAAR = _aadhaar()
AADHAAR_SPACED = f"{AADHAAR[:4]} {AADHAAR[4:8]} {AADHAAR[8:]}"
PAN = "ABCPE1234F"
CARD = "4111 1111 1111 1111"


def cats(text: str, **kw) -> list[str]:
    return [f.category for f in pii.detect(text, **kw)]


# ---------------------------------------------------------------------------
# 1. detection
# ---------------------------------------------------------------------------
def test_checksums():
    assert pii.verhoeff_ok("2363") and not pii.verhoeff_ok("2364")
    assert pii.verhoeff_ok(AADHAAR) and not pii.verhoeff_ok(AADHAAR[:-1] + str((int(AADHAAR[-1]) + 1) % 10))
    assert pii.luhn_ok("4111111111111111") and not pii.luhn_ok("4111111111111112")
    assert pii.luhn_ok("79927398713") and not pii.luhn_ok("79927398710")


def test_detect_pan():
    assert cats(f"My PAN is {PAN}.") == ["PAN"]
    assert cats("Code ABCDE1234F") == []  # 4th letter is not a valid PAN holder type
    assert cats("ref XABCPE1234F9") == []  # part of a longer token
    assert cats(f"pan {PAN.lower()}") == []


def test_detect_aadhaar_needs_valid_verhoeff():
    assert cats(f"Aadhaar {AADHAAR_SPACED}") == ["AADHAAR"]
    assert cats(f"Aadhaar {AADHAAR}") == ["AADHAAR"]
    bad = AADHAAR[:-1] + str((int(AADHAAR[-1]) + 1) % 10)
    assert cats(f"Aadhaar {bad}") == []  # checksum fails → not flagged
    assert cats("Invoice no 1234 5678 9012") == [] or not pii.verhoeff_ok("123456789012")


def test_detect_card_needs_luhn():
    assert cats(f"Card {CARD} exp 12/27") == ["CARD"]
    assert cats("Card 4111-1111-1111-1111") == ["CARD"]
    assert cats("Card 4111111111111112") == []  # Luhn fails
    assert cats("Order 1234567890123") == []  # Luhn-valid or not, a 1-prefix is not a card network


def test_detect_passport_ifsc_bank_account_by_context():
    assert cats("Passport No: K1234567") == ["PASSPORT"]
    assert cats("Ticket K1234567") == []  # same shape without the word passport
    assert cats("IFSC HDFC0001234") == ["IFSC"]
    assert cats("A/c no. 001234567890 at HDFC") == ["BANK_ACCOUNT"]
    assert cats("Account number: 50100234567891") == ["BANK_ACCOUNT"]
    assert cats("Total rows 001234567890") == []  # long number with no account keyword


def test_detect_contacts_toggle_and_allowed_domains():
    text = "Mail ravi.k@gmail.com or priya@acme.co.in, call +91 98765 43210 / 9876543210"
    assert cats(text) == ["EMAIL", "EMAIL", "PHONE", "PHONE"]
    assert cats(text, allowed_domains=["acme.co.in"]) == ["EMAIL", "PHONE", "PHONE"]
    assert cats(text, contacts=False) == []
    assert cats("Revenue grew 9876543210 rupees? no: 98765") in (["PHONE"], [])  # bare 10-digit mobile shape


def test_detect_does_not_flag_placeholders_or_ordinary_text():
    assert pii.detect("Use [PAN_1] and [PHONE_2] here") == []
    assert pii.detect("Q3 revenue was 4,512,300 and margin 12.5% on 2026-12-08") == []


# ---------------------------------------------------------------------------
# 2. reversible masking
# ---------------------------------------------------------------------------
def test_reversible_masking_roundtrip_and_stable_placeholders():
    v = pii.Vault()
    text = f"PAN {PAN}, Aadhaar {AADHAAR_SPACED}, card {CARD}, PAN again {PAN}, phone 9876543210"
    r = pii.mask(text, v)
    assert PAN not in r.text and AADHAAR_SPACED not in r.text and CARD not in r.text
    assert r.text.count("[PAN_1]") == 2 and "[AADHAAR_1]" in r.text and "[CARD_1]" in r.text and "[PHONE_1]" in r.text
    assert r.new == {"PAN": 1, "AADHAAR": 1, "CARD": 1, "PHONE": 1}
    assert v.unmask(r.text) == text
    r2 = pii.mask("second PAN BNZPM2501K and first " + PAN, v)
    assert "[PAN_2]" in r2.text and "[PAN_1]" in r2.text
    assert v.unmask("unknown [PAN_9] stays") == "unknown [PAN_9] stays"


def test_vault_exempt_and_reload():
    rows: dict = {}
    ex: list = []
    v = pii.Vault(persist=lambda ph, c, val: rows.__setitem__(ph, (c, val)), persist_exempt=ex.append)
    pii.mask(f"PAN {PAN}", v)
    v.allow([CARD])
    assert rows == {"[PAN_1]": ("PAN", PAN)} and ex == [CARD]
    again = pii.Vault(rows, ex)
    r = pii.mask(f"{PAN} {CARD} BNZPM2501K", again)
    assert r.text == f"[PAN_1] {CARD} [PAN_2]"


def test_stream_unmasker_handles_split_placeholders():
    v = pii.Vault()
    pii.mask(f"PAN {PAN}", v)
    u = pii.StreamUnmasker(v)
    out = [u.push(x) for x in ["Your PAN is [P", "AN_", "1]. Done [", "see above]"]]
    assert "".join(out) + u.flush() == f"Your PAN is {PAN}. Done [see above]"
    assert out[0] == "Your PAN is " and out[2].startswith(PAN)


def test_guarded_model_masks_messages_and_unmasks_reply():
    sent: list = []

    class Cloud:
        def bind_tools(self, tools, **kw):
            return self

        def invoke(self, msgs, config=None, **kw):
            sent.append(msgs)
            return AIMessage(content="Saved for [PAN_1].", tool_calls=[
                {"name": "write_text_file", "args": {"path": "id.txt", "content": "PAN: [PAN_1]"}, "id": "c1"}])

    guard = pii.Guard(pii.Vault())
    msgs = [HumanMessage(f"Store PAN {PAN}"),
            AIMessage(content="", tool_calls=[{"name": "read_text_file", "args": {"path": f"{PAN}.txt"}, "id": "c0"}]),
            ToolMessage(content=f"Aadhaar {AADHAAR}", tool_call_id="c0")]
    ai = pii.GuardedModel(Cloud(), guard).bind_tools([]).invoke(msgs)
    out = sent[0]
    assert out[0].content == "Store PAN [PAN_1]" and out[1].tool_calls[0]["args"]["path"] == "[PAN_1].txt"
    assert out[2].content == "Aadhaar [AADHAAR_1]" and out[2].tool_call_id == "c0"
    assert ai.content == f"Saved for {PAN}." and ai.tool_calls[0]["args"]["content"] == f"PAN: {PAN}"
    assert guard.masked == {"AADHAAR": 1, "PAN": 1}
    assert msgs[0].content == f"Store PAN {PAN}"  # originals untouched


# ---------------------------------------------------------------------------
# 3. agent runs (cloud only)
# ---------------------------------------------------------------------------
def _script(container, *items):
    m = ScriptedChatModel(script=list(items), calls=[])
    container.agent.llm_override = lambda: m
    return m


def _cloud(container, mode="warn", **extra):
    container.settings.update({"llm": {"mode": "cloud"}, "pii": {"mode": mode, **extra}})


def _run(container, tid, text, **kw):
    return parse_sse("".join(container.agent.stream_chat(tid, text, **kw)))


def _sent_text(model) -> str:
    return "\n".join(str(m.content) for call in model.calls for m in call)


def test_local_mode_bypasses_guard(container):
    container.settings.update({"pii": {"mode": "auto_mask"}})  # still local
    m = _script(container, "ok")
    tid = container.agent.create_thread()["thread_id"]
    ev = _run(container, tid, f"PAN {PAN}")
    assert PAN in _sent_text(m) and "pii.review" not in [e for e, _ in ev]


def test_cloud_off_mode_sends_raw(container):
    _cloud(container, "off")
    m = _script(container, "ok")
    tid = container.agent.create_thread()["thread_id"]
    _run(container, tid, f"PAN {PAN}")
    assert PAN in _sent_text(m)


def test_cloud_auto_mask_end_to_end(container, workspace):
    _cloud(container, "auto_mask")
    (workspace / "kyc.txt").write_text(f"Customer Aadhaar {AADHAAR_SPACED}\nCard {CARD}", encoding="utf-8")
    m = _script(container,
                [("read_text_file", {"path": "kyc.txt"})],
                [("write_text_file", {"path": "ids.txt", "content": "PAN [PAN_1]; Aadhaar [AADHAAR_1]"})],
                "Wrote [PAN_1] and [AADHAAR_1] to ids.txt.")
    tid = container.agent.create_thread()["thread_id"]
    ev = _run(container, tid, f"Read kyc.txt and save PAN {PAN} with the Aadhaar to ids.txt")
    names = [e for e, _ in ev]
    assert "pii.review" not in names
    sent = _sent_text(m)
    assert PAN not in sent and AADHAAR_SPACED not in sent and CARD not in sent
    assert "[PAN_1]" in sent and "[AADHAAR_1]" in sent and "[CARD_1]" in sent
    # tools got the real values back
    assert (workspace / "ids.txt").read_text(encoding="utf-8") == f"PAN {PAN}; Aadhaar {AADHAAR_SPACED}"
    final = next(d for e, d in ev if e == "message.final")
    assert final["text"] == f"Wrote {PAN} and {AADHAAR_SPACED} to ids.txt."
    deltas = "".join(d["text"] for e, d in ev if e == "message.delta")
    assert "[PAN_1]" not in deltas
    masked = next(d for e, d in ev if e == "pii.masked")
    assert {i["category"]: i["count"] for i in masked["items"]} == {"AADHAAR": 1, "CARD": 1, "PAN": 1}
    # the vault survives a restart of the service (stored per chat) and the thread view shows real values
    th = container.agent.get_thread(tid)
    assert PAN in th["messages"][0]["content"]
    assert container.agent._vault(tid).by_placeholder["[PAN_1]"] == PAN
    container.agent.delete_thread(tid)
    assert container.db.query("SELECT * FROM pii_vault WHERE thread_id=?", (tid,)) == []


def test_cloud_warn_mode_review_then_mask(container):
    _cloud(container)
    m = _script(container, "Got it, [PAN_1].")
    tid = container.agent.create_thread()["thread_id"]
    ev = _run(container, tid, f"My PAN is {PAN}, phone 9876543210")
    assert [e for e, _ in ev] == ["pii.review", "run.completed"]
    review = ev[0][1]
    assert review["total"] == 2 and {i["label"] for i in review["items"]} == {"PAN", "Phone"}
    assert m.calls == [] and container.agent.get_thread(tid)["messages"] == []  # nothing sent or stored
    ev = _run(container, tid, f"My PAN is {PAN}, phone 9876543210", pii_decision="mask")
    assert PAN not in _sent_text(m) and "9876543210" not in _sent_text(m)
    assert next(d for e, d in ev if e == "message.final")["text"] == f"Got it, {PAN}."


def test_cloud_warn_mode_send_anyway_exempts_only_those_values(container, workspace):
    _cloud(container)
    (workspace / "other.txt").write_text("Other PAN BNZPM2501K", encoding="utf-8")
    m = _script(container, [("read_text_file", {"path": "other.txt"})], "ok")
    tid = container.agent.create_thread()["thread_id"]
    _run(container, tid, f"Check PAN {PAN} against other.txt", pii_decision="send")
    sent = _sent_text(m)
    assert PAN in sent  # approved by the user
    assert "BNZPM2501K" not in sent and "[PAN_1]" in sent  # tool output is still masked


def test_scheduled_run_masks_instead_of_asking(container):
    _cloud(container)
    m = _script(container, "ok")
    tid = container.agent.create_thread()["thread_id"]
    ev = _run(container, tid, f"PAN {PAN}", auto_tier2=True)
    assert "pii.review" not in [e for e, _ in ev] and PAN not in _sent_text(m)


def test_pii_settings_validation_and_api(client):
    from core.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        client.container.settings.update({"pii": {"mode": "loud"}})
    assert client.container.settings.get("pii.mode") == "warn"
    _cloud(client.container)
    _script(client.container, "ok")
    r = client.post("/api/chat/stream", json={"message": f"PAN {PAN}", "pii_decision": "maybe"})
    assert r.status_code == 422
    r = client.post("/api/chat/stream", json={"message": f"PAN {PAN}"})
    ev = parse_sse(r.text)
    assert ev[0][0] == "pii.review" and r.headers["X-Thread-Id"]
    r = client.post("/api/chat/stream", json={"thread_id": r.headers["X-Thread-Id"], "message": f"PAN {PAN}",
                                              "pii_decision": "mask"})
    assert "message.final" in [e for e, _ in parse_sse(r.text)]


# ---------------------------------------------------------------------------
# 4. audio_transcribe (mocked backend)
# ---------------------------------------------------------------------------
def _wav(path: Path, seconds: float = 1.0) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return path


def _fake_model(settings) -> Path:
    from llm.speech_models import speech_dir

    d = speech_dir(settings) / "whisper-base.en"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text("{}")
    (d / "model.bin").write_bytes(b"x" * 10)
    return d


@pytest.fixture
def fake_backend(monkeypatch, tmp_path):
    from tools import audio

    calls: list = []

    def backend(model_dir, path, language):
        calls.append((model_dir.name, path.name, language))
        segs = [(0.0, 4.2, " Good morning, let's start."), (4.2, 65.0, " Priya will send the budget by Friday."),
                (65.0, 3725.5, " Decision: we go with vendor B.")]
        return iter(segs), {"duration": 3725.5, "language": language or "en"}

    monkeypatch.setattr(audio, "TRANSCRIBER", backend)
    monkeypatch.setattr(audio, "TRANSCRIPTS_DIR", tmp_path / "transcripts")
    return calls


def test_audio_transcribe_without_model_is_graceful(ctx, workspace, monkeypatch, tmp_path):
    from tools import audio

    monkeypatch.setattr(audio, "TRANSCRIPTS_DIR", tmp_path / "transcripts")
    r = execute_call(ctx, "audio_transcribe", {"path": str(_wav(workspace / "standup.wav"))})
    assert not r.ok and "Settings → Models" in r.summary and r.data == {"needs_model": True}


def test_audio_transcribe_mocked_backend(ctx, workspace, fake_backend):
    _fake_model(ctx.settings)
    progress: list = []
    ctx.progress_cb = lambda msg, pct: progress.append((msg, pct))
    wav = _wav(workspace / "standup.m4a")  # the extension decides; the backend is mocked
    r = execute_call(ctx, "audio_transcribe", {"path": str(wav)})
    assert r.ok, r.summary
    assert "3 segment(s)" in r.summary and "01:02:05 long" in r.summary
    assert r.data["text"].splitlines() == ["[00:00:00] Good morning, let's start.",
                                           "[00:00:04] Priya will send the budget by Friday.",
                                           "[00:01:05] Decision: we go with vendor B."]
    assert r.preview["kind"] == "text" and r.preview["source"] == "audio" and "vendor B" in r.preview["text"]
    pcts = [p for _, p in progress if p is not None]
    assert pcts and pcts == sorted(pcts) and max(pcts) <= 0.99 and "Transcribing standup.m4a" in progress[-1][0]
    assert Path(r.data["transcript_file"]).read_text(encoding="utf-8") == r.data["text"]
    # second call: cached, the backend is not run again
    r2 = execute_call(ctx, "audio_transcribe", {"path": str(wav)})
    assert r2.ok and "(from cache)" in r2.summary and len(fake_backend) == 1
    # language is passed through and is part of the cache key
    execute_call(ctx, "audio_transcribe", {"path": str(wav), "language": "hi"})
    assert fake_backend[-1] == ("whisper-base.en", "standup.m4a", "hi")


def test_audio_transcribe_rejects_and_reports_errors(ctx, workspace, monkeypatch, tmp_path):
    from tools import audio

    _fake_model(ctx.settings)
    monkeypatch.setattr(audio, "TRANSCRIPTS_DIR", tmp_path / "transcripts")
    (workspace / "notes.txt").write_text("x")
    r = execute_call(ctx, "audio_transcribe", {"path": str(workspace / "notes.txt")})
    assert not r.ok and "not a supported audio file" in r.summary

    def broken(model_dir, path, language):
        raise RuntimeError("Invalid data found when processing input")

    monkeypatch.setattr(audio, "TRANSCRIBER", broken)
    r = execute_call(ctx, "audio_transcribe", {"path": str(_wav(workspace / "bad.ogg"))})
    assert not r.ok and "Could not transcribe bad.ogg" in r.summary


def test_audio_transcribe_cancel(ctx, workspace, monkeypatch, tmp_path):
    from tools import audio

    _fake_model(ctx.settings)
    monkeypatch.setattr(audio, "TRANSCRIPTS_DIR", tmp_path / "transcripts")
    ctx.cancel = threading.Event()

    def slow(model_dir, path, language):
        def gen():
            yield (0.0, 1.0, "one")
            ctx.cancel.set()
            yield (1.0, 2.0, "two")
        return gen(), {"duration": 10}

    monkeypatch.setattr(audio, "TRANSCRIBER", slow)
    r = execute_call(ctx, "audio_transcribe", {"path": str(_wav(workspace / "long.mp3"))})
    assert not r.ok and "ancel" in r.summary
    assert not list((tmp_path / "transcripts").glob("long_*.txt"))  # nothing half-written is cached


def test_audio_agent_turn_selects_audio_group(container, workspace, fake_backend, monkeypatch):
    from tools import audio

    monkeypatch.setattr(audio, "TRANSCRIPTS_DIR", container.transcripts_dir)
    _fake_model(container.settings)
    _wav(workspace / "call.wav")
    m = _script(container, [("audio_transcribe", {"path": "call.wav"})], "Priya sends the budget by Friday.")
    tid = container.agent.create_thread()["thread_id"]
    ev = _run(container, tid, "Transcribe call.wav and list the action items")
    assert "audio_transcribe" in m.bound[0]
    res = next(d for e, d in ev if e == "tool.result")
    assert res["ok"] and res["preview"]["source"] == "audio"
    # the cached transcript is readable by other tools (read-only sandbox root)
    path = Path(json.loads(next(msg.content for msg in m.calls[1] if isinstance(msg, ToolMessage)))["data"]
                ["transcript_file"])
    assert container.sandbox.is_read_only(path)


def _select(text, files=()):
    from agent.graph import select_tools
    from tools.base import REGISTRY

    return select_tools(text, files, specs=list(REGISTRY.values()))  # every tool, as on Windows


def test_audio_tool_selection():
    select_tools = _select

    for text in ("transcribe the meeting recording", "summarise this voice note", "turn standup.mp3 into minutes"):
        assert "audio" in select_tools(text).groups, text
    assert "audio" in select_tools("what was said?", ["C:/w/board.m4a"]).groups
    assert "audio" not in select_tools("make a deck from sales.xlsx").groups
    sel = select_tools("Transcribe the recording, create minutes in Word and draft an Outlook email")
    assert {"audio", "word", "outlook"} <= sel.groups and not sel.dropped and sel.est_tokens <= 3600


# ---------------------------------------------------------------------------
# 5. speech models (Settings → Models)
# ---------------------------------------------------------------------------
def test_speech_model_download_import_activate_delete(client, tmp_path, monkeypatch):
    from llm.speech_models import SPEECH_FILES

    root = tmp_path / "mirror"
    repo = root / "Systran" / "faster-whisper-base.en" / "resolve" / "main"
    repo.mkdir(parents=True)
    for name in SPEECH_FILES:
        (repo / name).write_bytes(b"{}" if name == "config.json" else b"w" * (2 * 1024 * 1024))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=str(root)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    c = client.container
    try:
        c.settings.update({"hf_endpoint": f"http://127.0.0.1:{srv.server_address[1]}"})
        ov = client.get("/api/models/speech").json()
        assert ov["installed"] == [] and ov["catalog"][0]["id"] == "whisper-base.en" and ov["engine_available"]
        did = client.post("/api/models/speech/download", json={"catalog_id": "whisper-base.en"}).json()["download_id"]
        for _ in range(200):
            st = c.models.download_status(did)
            if st["state"] in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st
        events = parse_sse(client.get(f"/api/models/download/{did}/events").text)
        assert events[-1][0] == "done"
        ov = client.get("/api/models/speech").json()
        assert [m["id"] for m in ov["installed"]] == ["whisper-base.en"] and ov["installed"][0]["active"]
        assert ov["catalog"][0]["installed"] and c.settings.get("audio.whisper_model") == "whisper-base.en"
    finally:
        srv.shutdown()
    # import a model folder copied from a USB stick
    src = tmp_path / "usb" / "whisper-small.en"
    src.mkdir(parents=True)
    (src / "config.json").write_text("{}")
    (src / "model.bin").write_bytes(b"m" * 100)
    assert client.post("/api/models/speech/import", json={"path": str(src)}).json()["id"] == "whisper-small.en"
    assert client.post("/api/models/speech/import", json={"path": str(tmp_path)}).status_code == 422
    assert client.post("/api/models/speech/whisper-small.en/activate").status_code == 200
    from llm.speech_models import active_speech_model

    assert active_speech_model(c.settings).name == "whisper-small.en"
    monkeypatch.setattr("llm.speech_models.send2trash", lambda p: __import__("shutil").rmtree(p))
    assert client.delete("/api/models/speech/whisper-small.en").status_code == 204
    assert c.settings.get("audio.whisper_model") is None
    assert active_speech_model(c.settings).name == "whisper-base.en"  # falls back to the other installed one
    assert client.delete("/api/models/speech/nope").status_code == 404


# ---------------------------------------------------------------------------
# 6. built-in skill
# ---------------------------------------------------------------------------
def test_sixth_builtin_skill(tmp_path):
    from core.skills import SkillStore, render

    store = SkillStore(tmp_path / "skills")
    added = store.install_builtins()
    assert len(added) == 6 and "meeting-recording-to-minutes" in added
    sk = store.skill("meeting-recording-to-minutes")
    assert sk.name == "Meeting Recording → Minutes & Outlook Draft"
    msg = render(sk, {"recording": "standup.m4a", "recipients": "team@acme.com"})
    assert "audio_transcribe" in msg and "standup.m4a" in msg and "outlook_create_draft" in msg
    sel = _select(msg)
    assert {"audio", "word", "outlook"} <= sel.groups and sel.est_tokens <= 3600
