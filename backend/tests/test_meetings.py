"""Live Meeting Recorder & Auto-MoM (SPEC §26)."""
from __future__ import annotations

import hashlib
import json
import sys
import types
import wave
from pathlib import Path

import pytest

from core.errors import ValidationFailed
from tools.base import execute_call


class FakeClock:
    def __init__(self, t: float = 100.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def _frames(path: Path) -> tuple[int, int]:
    with wave.open(str(path), "rb") as w:
        return w.getnframes(), w.getframerate()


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


# ---------------------------------------------------------------------------
# 1. capture: channels stay aligned with the wall clock
# ---------------------------------------------------------------------------
def test_channel_writer_pads_silence_while_nothing_plays(tmp_path):
    from core.meeting_recorder import ChannelWriter

    clk = FakeClock()
    w = ChannelWriter(tmp_path / "others.wav", 1000, 1, clock=clk)
    w.write(b"\x01\x00" * 100)          # 0.1 s of audio at t=0
    clk.t += 5.0                         # loopback is silent for 5 s (no callbacks)
    w.write(b"\x01\x00" * 100)          # sound again: the 4.9 s gap is filled before it
    assert 4900 <= w.frames <= 5100
    assert w.close(duration_s=8.0) == pytest.approx(8.0)  # padded to the meeting length on stop
    assert _frames(tmp_path / "others.wav") == (8000, 1000)


def test_demo_recording_start_stop_status_and_sessions(tmp_path):
    from core.meeting_recorder import DemoBackend, MeetingRecorder
    from core.settings import Settings

    clk = FakeClock()
    rec = MeetingRecorder(tmp_path / "rec", Settings(tmp_path / "c.json"), backend_factory=DemoBackend, clock=clk)
    assert rec.status()["state"] == "idle"
    with pytest.raises(ValidationFailed):
        rec.stop()
    s = rec.start("Weekly sync")
    assert s["mode"] == "demo" and s["channels"] == ["me", "others"]
    with pytest.raises(ValidationFailed, match="already"):
        rec.start()
    clk.t += 12.5
    st = rec.status()
    assert st["state"] == "recording" and st["elapsed_sec"] == 12.5 and st["session_id"] == s["session_id"]
    out = rec.stop()
    assert out["duration_sec"] == 12.5 and len(out["files"]) == 2
    me, others = (_frames(Path(f)) for f in out["files"])
    assert me == others == (200000, 16000)  # both channels exactly the meeting length
    meta = json.loads((Path(s["folder"]) / "session.json").read_text())
    assert meta["status"] == "recorded" and meta["title"] == "Weekly sync"
    assert rec.status()["state"] == "idle" and rec.status()["last"]["session_id"] == s["session_id"]
    lst = rec.sessions()
    assert lst[0]["session_id"] == s["session_id"] and lst[0]["has_audio"] and not lst[0]["has_transcript"]
    rec.delete(s["session_id"])
    assert rec.sessions() == []


def test_auto_stop_and_shutdown_flush(tmp_path):
    from core.meeting_recorder import DemoBackend, MeetingRecorder
    from core.settings import Settings

    clk = FakeClock()
    rec = MeetingRecorder(tmp_path / "rec", Settings(tmp_path / "c.json"), backend_factory=DemoBackend, clock=clk)
    rec.start()
    clk.t += 3
    rec._auto_stop()  # what the max-length timer calls
    assert rec.state == "idle" and rec.last["auto_stopped"] is True
    rec.start()
    rec.shutdown()  # app quitting mid-recording still leaves valid files
    assert rec.state == "idle" and all(Path(f).is_file() for f in rec.last["files"])


def test_crashed_recording_is_recovered_on_next_start(tmp_path):
    from core.meeting_recorder import DemoBackend, MeetingRecorder
    from core.settings import Settings

    clk = FakeClock()
    root = tmp_path / "rec"
    rec = MeetingRecorder(root, Settings(tmp_path / "c.json"), backend_factory=DemoBackend, clock=clk)
    s = rec.start()
    for w in rec._writers.values():  # audio reached the disk, but the app died before closing the files
        w.write(b"\x01\x00" * 16000 * 3)
        w._w._file.flush()
    rec2 = MeetingRecorder(root, Settings(tmp_path / "c.json"), backend_factory=DemoBackend, clock=clk)
    meta = json.loads((Path(s["folder"]) / "session.json").read_text())
    assert meta["status"] == "recovered" and meta["duration_sec"] == 3.0
    assert _frames(Path(s["folder"]) / "me.wav") == (48000, 16000)
    assert rec2.recover() == []  # only once


def test_wasapi_backend_with_fake_pyaudiowpatch(tmp_path, monkeypatch):
    """The Windows path: default mic + WASAPI loopback opened as two callback streams."""
    opened: list = []

    class Stream:
        def __init__(self, cb, kw):
            self.cb, self.kw, self.stopped = cb, kw, False

        def start_stream(self):
            self.cb(b"\x02\x00" * self.kw["channels"] * 160, 160, None, 0)

        def stop_stream(self):
            self.stopped = True

        def close(self):
            pass

    class PyAudio:
        def get_default_wasapi_loopback(self):
            return {"name": "Speakers (Realtek) [Loopback]", "defaultSampleRate": 48000.0,
                    "maxInputChannels": 2, "index": 7}

        def get_default_input_device_info(self):
            return {"name": "Microphone Array", "defaultSampleRate": 16000.0, "maxInputChannels": 1, "index": 2}

        def open(self, **kw):
            s = Stream(kw["stream_callback"], kw)
            opened.append(s)
            return s

        def terminate(self):
            pass

    fake = types.SimpleNamespace(PyAudio=PyAudio, paInt16=8, paContinue=0)
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", fake)
    from core.meeting_recorder import MeetingRecorder, WasapiBackend
    from core.settings import Settings

    b = WasapiBackend()
    devs = b.devices()
    assert devs["loopback"]["name"].endswith("[Loopback]") and devs["microphone"]["rate"] == 16000
    rec = MeetingRecorder(tmp_path / "rec", Settings(tmp_path / "c.json"), backend_factory=lambda: b)
    s = rec.start()
    assert s["mode"] == "wasapi" and len(opened) == 2
    assert {o.kw["input_device_index"] for o in opened} == {2, 7} and all(o.kw["input"] for o in opened)
    out = rec.stop()
    assert all(o.stopped for o in opened)
    rates = sorted(_frames(Path(f))[1] for f in out["files"])
    assert rates == [16000, 48000]  # each channel keeps its device's own rate


def test_devices_report_unavailable_cleanly(tmp_path):
    from core.meeting_recorder import MeetingRecorder
    from core.settings import Settings

    def broken():
        raise OSError("audio service is not running")

    rec = MeetingRecorder(tmp_path / "rec", Settings(tmp_path / "c.json"), backend_factory=broken)
    d = rec.devices()
    assert d["available"] is False and "audio service" in d["reason"]
    with pytest.raises(ValidationFailed, match="Could not start"):
        rec.start()
    assert list((tmp_path / "rec").iterdir()) == []  # no half-made session folder left behind


# ---------------------------------------------------------------------------
# 2. speaker-labelled merge
# ---------------------------------------------------------------------------
def test_merge_interleaves_labels_joins_and_drops_echo():
    from tools.audio import format_meeting, merge_segments

    me = [(1.0, 3.0, " Morning all, shall we start?"), (3.5, 5.0, " First the budget."),
          (10.2, 12.0, " Priya will send the numbers by Friday."),   # echo of the speaker line below
          (20.0, 22.0, " Agreed, vendor B it is.")]
    others = [(6.0, 9.0, " Sure. I have the Q3 figures."), (10.0, 12.5, "Priya will send the numbers by Friday"),
              (14.0, 15.0, "  ")]
    merged = merge_segments(me, others)
    assert [w for *_, w in merged] == ["Me", "Others", "Me"]  # the two Others lines are 1 s apart → joined
    assert merged[1][2] == "Sure. I have the Q3 figures. Priya will send the numbers by Friday"
    assert merged[0][2] == "Morning all, shall we start? First the budget."  # short pause → one line
    text = format_meeting(merged)
    assert text.splitlines()[0] == "[00:00:01] [Me] Morning all, shall we start? First the budget."
    assert text.count("Priya will send") == 1 and "[00:00:20] [Me] Agreed, vendor B it is." in text


def test_audio_transcribe_meeting_folder(ctx, tmp_path, monkeypatch):
    from tools import audio

    rec_root = tmp_path / "recordings"
    folder = rec_root / "20261208-143000-ab12"
    folder.mkdir(parents=True)
    _wav(folder / "me.wav", 2.0)
    _wav(folder / "others.wav", 2.0)
    ctx.sandbox.read_only_roots.append(rec_root.resolve())
    _fake_model(ctx.settings)
    calls: list = []

    def backend(model_dir, path, language):
        calls.append(path.name)
        if path.name == "me.wav":
            return iter([(0.5, 1.0, " Hi, it's me."), (1.6, 1.9, " Over to you.")]), {"duration": 2.0}
        return iter([(1.1, 1.5, " Hello from the call.")]), {"duration": 2.0}

    monkeypatch.setattr(audio, "TRANSCRIBER", backend)
    progress: list = []
    ctx.progress_cb = lambda m, p: progress.append((m, p))
    r = execute_call(ctx, "audio_transcribe", {"path": str(folder)})
    assert r.ok, r.summary
    assert calls == ["me.wav", "others.wav"]
    assert "3 line(s) (2 from Me, 1 from Others)" in r.summary
    out = (folder / "transcript.md").read_text(encoding="utf-8")
    assert out.startswith("# Meeting transcript — 08 Dec 2026 14:30")
    assert "[00:00:00] [Me] Hi, it's me.\n[00:00:01] [Others] Hello from the call.\n[00:00:01] [Me] Over to you." in out
    assert any("(Others)" in m for m, _ in progress)
    pcts = [p for _, p in progress if p is not None]
    assert pcts == sorted(pcts) and max(pcts) <= 0.99
    # asking again reuses transcript.md
    r2 = execute_call(ctx, "audio_transcribe", {"path": str(folder)})
    assert "(from cache)" in r2.summary and calls == ["me.wav", "others.wav"]


def test_meeting_audio_deleted_after_transcription_when_set(ctx, tmp_path, monkeypatch):
    from tools import audio

    rec_root = tmp_path / "recordings"
    folder = rec_root / "20261208-150000-cd34"
    folder.mkdir(parents=True)
    _wav(folder / "me.wav")
    _wav(folder / "others.wav")
    ctx.sandbox.read_only_roots.append(rec_root.resolve())
    _fake_model(ctx.settings)
    ctx.settings.update({"meetings": {"delete_audio_after": True}})
    monkeypatch.setattr(audio, "TRANSCRIBER", lambda m, p, lang: (iter([(0.1, 0.5, "Hello")]), {"duration": 1.0}))
    r = execute_call(ctx, "audio_transcribe", {"path": str(folder)})
    assert r.ok and "audio deleted" in r.summary
    assert not (folder / "me.wav").exists() and (folder / "transcript.md").is_file()


def test_meeting_folder_without_model_is_graceful(ctx, tmp_path):
    rec_root = tmp_path / "recordings"
    folder = rec_root / "20261208-160000-ef56"
    folder.mkdir(parents=True)
    _wav(folder / "me.wav")
    ctx.sandbox.read_only_roots.append(rec_root.resolve())
    r = execute_call(ctx, "audio_transcribe", {"path": str(folder)})
    assert not r.ok and r.data == {"needs_model": True}


# ---------------------------------------------------------------------------
# 3. API + Auto-MoM hand-off
# ---------------------------------------------------------------------------
def test_meeting_api_flow_and_mom_handoff(client, workspace, monkeypatch):
    from core.meeting_recorder import DemoBackend
    from core.skills import render

    c = client.container
    c.meetings._factory = DemoBackend
    d = client.get("/api/meetings/devices").json()
    assert d["available"] and d["mode"] == "demo" and d["loopback"]["name"]
    assert client.get("/api/meetings/status").json()["state"] == "idle"
    assert client.post("/api/meetings/stop").status_code == 422
    s = client.post("/api/meetings/start", json={"title": "Client call"}).json()
    assert client.post("/api/meetings/start").status_code == 422
    assert client.get("/api/meetings/status").json()["state"] == "recording"
    out = client.post("/api/meetings/stop").json()
    assert out["session_id"] == s["session_id"] and len(out["files"]) == 2
    assert client.get("/api/meetings").json()["items"][0]["session_id"] == s["session_id"]
    # the recording folder is readable by the agent's tools
    assert c.sandbox.resolve(s["folder"]).is_dir()
    prep = client.post(f"/api/meetings/{s['session_id']}/prepare").json()
    assert prep["skill"]["id"] == "meeting-recording-to-minutes"
    assert Path(prep["save_to"]) == workspace.resolve() / "Meeting minutes" and Path(prep["save_to"]).is_dir()
    msg = render(c.skills.skill(prep["skill"]["id"]), prep["inputs"])
    assert s["folder"] in msg and prep["save_to"] in msg and "leave the To line empty" in msg
    assert "[Me]" in msg  # the skill explains the speaker labels
    assert client.post("/api/meetings/nope/prepare").status_code == 404
    assert client.delete(f"/api/meetings/{s['session_id']}").status_code == 204


def test_prepare_without_workspace_or_skill(client, workspace):
    from core.meeting_recorder import DemoBackend

    c = client.container
    c.meetings._factory = DemoBackend
    client.post("/api/meetings/start")
    sid = client.post("/api/meetings/stop").json()["session_id"]
    (c.skills.dir / "meeting-recording-to-minutes.md").unlink()
    r = client.post(f"/api/meetings/{sid}/prepare")
    assert r.status_code == 404 and "Restore it" in r.json()["error"]["message"]


def test_meetings_settings_validation(client, workspace):
    assert client.patch("/api/settings", json={"meetings": {"max_minutes": 2}}).status_code == 422
    assert client.patch("/api/settings", json={"meetings": {"minutes_workspace_id": "nope"}}).status_code == 422
    ws_id = client.container.settings.workspaces()[0]["id"]
    r = client.patch("/api/settings", json={"meetings": {"max_minutes": "90", "minutes_workspace_id": ws_id,
                                                          "delete_audio_after": 1}})
    assert r.status_code == 200
    m = client.container.settings.get("meetings")
    assert m == {"max_minutes": 90, "delete_audio_after": True, "minutes_workspace_id": ws_id}


# ---------------------------------------------------------------------------
# 4. built-in skill upgrade (unedited old copies get the new release)
# ---------------------------------------------------------------------------
def test_unedited_old_builtin_is_upgraded_but_edits_are_kept(tmp_path):
    from core.skills import BUILTIN_DIR, SkillStore

    sup = json.loads((BUILTIN_DIR / "_superseded.json").read_text(encoding="utf-8"))
    old_hash = sup["meeting-recording-to-minutes"][0]
    store = SkillStore(tmp_path / "skills")
    store.install_builtins()
    target = store.dir / "meeting-recording-to-minutes.md"
    new_text = target.read_text(encoding="utf-8")
    assert "save_to" in new_text
    # an install from v1.7–v1.9 (CRLF line endings, as git on Windows may write them)
    old = (Path(__file__).parent / "data_old_meeting_skill.md").read_text(encoding="utf-8")
    assert hashlib.sha256(old.encode()).hexdigest() == old_hash
    target.write_bytes(old.replace("\n", "\r\n").encode())
    assert "meeting-recording-to-minutes" in store.install_builtins()
    assert target.read_text(encoding="utf-8") == new_text
    target.write_text(old + "\nMy own note.\n", encoding="utf-8")  # edited by the user → left alone
    store.install_builtins()
    assert "My own note." in target.read_text(encoding="utf-8")


def test_self_test_includes_meeting_recorder(capsys):
    from main import self_test

    self_test()
    out = capsys.readouterr().out
    r = json.loads(out[out.index("{"):])
    assert r.get("meeting_recorder") == "ok", r.get("meeting_recorder")
