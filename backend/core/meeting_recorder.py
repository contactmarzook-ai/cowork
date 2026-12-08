"""Live meeting recorder: two synchronised local WAV channels (SPEC §26.1).

``others.wav`` is the PC's speaker output (Teams, Google Meet in a browser, Zoom…) captured with WASAPI
*loopback* through PyAudioWPatch, so no virtual audio driver is needed. ``me.wav`` is the default microphone.
Both are written straight to ``%APPDATA%\\StarDesk\\recordings\\<session_id>\\``; nothing is transcribed while
the call runs, so the call and the local model do not fight for the CPU. After Stop, ``audio_transcribe`` on the
session folder transcribes each channel and merges them into one ``[Me]`` / ``[Others]`` transcript.

WASAPI loopback delivers no frames while nothing is playing, so every channel is padded with silence against the
wall clock: both files always have the real meeting length and their timestamps line up.

``COWORK_DEMO_AUDIO=1`` (or no PyAudioWPatch, i.e. not Windows) uses a demo backend that records silence, for
development, CI and screenshots.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

from core.errors import NotFound, ValidationFailed

log = logging.getLogger(__name__)

CHANNELS = ("me", "others")
PAD_AFTER_S = 0.25           # pad a channel with silence when it falls this far behind the wall clock
MIN_FREE_BYTES = 500 * 1024 ** 2
DEFAULT_MAX_MINUTES = 240
DEMO_RATE = 16000


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ChannelWriter:
    """A 16-bit PCM WAV file that stays in step with the wall clock (silence fills any gap)."""

    def __init__(self, path: Path, rate: int, channels: int, clock: Callable[[], float] = time.monotonic):
        self.path, self.rate, self.channels = path, int(rate), max(1, int(channels))
        self.clock = clock
        self.t0 = clock()
        self.frames = 0
        self._lock = threading.Lock()
        self._w = wave.open(str(path), "wb")
        self._w.setnchannels(self.channels)
        self._w.setsampwidth(2)
        self._w.setframerate(self.rate)

    def _pad_to(self, target_frames: int) -> None:
        missing = target_frames - self.frames
        if missing > 0:
            self._w.writeframes(b"\x00\x00" * self.channels * missing)
            self.frames += missing

    def write(self, data: bytes) -> None:
        n = len(data) // (2 * self.channels)
        with self._lock:
            if self._w is None:
                return
            expected = int((self.clock() - self.t0) * self.rate)
            if expected - (self.frames + n) > PAD_AFTER_S * self.rate:
                self._pad_to(expected - n)  # silence while nothing was playing
            self._w.writeframes(data)
            self.frames += n

    def close(self, duration_s: float | None = None) -> float:
        with self._lock:
            if self._w is None:
                return self.frames / self.rate
            if duration_s is not None:
                self._pad_to(int(duration_s * self.rate))
            self._w.close()
            self._w = None
            return self.frames / self.rate


def repair_wav(path: Path) -> float:
    """Fix the RIFF/data sizes of a WAV whose writer never closed it (app crash, power cut).

    ``wave`` writes the sizes only on close; the audio itself is on disk. Returns the recovered length (s).
    """
    import struct

    with open(path, "r+b") as f:
        head = f.read(44)
        if len(head) < 44 or head[:4] != b"RIFF" or head[8:12] != b"WAVE" or head[36:40] != b"data":
            return 0.0
        size = path.stat().st_size
        data = max(0, size - 44)
        channels, rate = struct.unpack("<HI", head[22:28])
        block = channels * 2 or 2
        data -= data % block
        f.seek(4)
        f.write(struct.pack("<I", 36 + data))
        f.seek(40)
        f.write(struct.pack("<I", data))
        f.truncate(44 + data)
    return data / float(block * (rate or 1))


class CaptureBackend(Protocol):
    mode: str

    def devices(self) -> dict: ...
    def start(self, writers_for: Callable[[str, int, int], ChannelWriter]) -> None: ...
    def stop(self) -> None: ...


class DemoBackend:
    """Records silence on both channels (development, CI, screenshots)."""

    mode = "demo"

    def devices(self) -> dict:
        return {"microphone": {"name": "Demo microphone", "rate": DEMO_RATE, "channels": 1},
                "loopback": {"name": "Demo speakers (loopback)", "rate": DEMO_RATE, "channels": 1}}

    def start(self, writers_for) -> None:
        for ch in CHANNELS:
            writers_for(ch, DEMO_RATE, 1)

    def stop(self) -> None:
        pass


class WasapiBackend:
    """Windows: default microphone + WASAPI loopback of the default speakers, via PyAudioWPatch."""

    mode = "wasapi"

    def __init__(self):
        import pyaudiowpatch  # noqa: F401  (raises ImportError off Windows)

        self._pa = None
        self._streams: list = []

    def _info(self) -> tuple[Any, dict | None, dict | None]:
        import pyaudiowpatch as pyaudio

        pa = pyaudio.PyAudio()
        try:
            loop = pa.get_default_wasapi_loopback()
        except Exception:  # no output device, or WASAPI unavailable
            loop = None
        try:
            mic = pa.get_default_input_device_info()
        except Exception:  # no microphone
            mic = None
        return pa, mic, loop

    @staticmethod
    def _dev(d: dict | None) -> dict | None:
        if not d:
            return None
        return {"name": str(d.get("name", "")), "rate": int(d.get("defaultSampleRate") or 48000),
                "channels": int(d.get("maxInputChannels") or 1) or 1, "index": int(d.get("index", -1))}

    def devices(self) -> dict:
        pa, mic, loop = self._info()
        try:
            return {"microphone": self._dev(mic), "loopback": self._dev(loop)}
        finally:
            pa.terminate()

    def start(self, writers_for) -> None:
        import pyaudiowpatch as pyaudio

        pa, mic, loop = self._info()
        self._pa = pa
        try:
            for ch, dev in (("me", self._dev(mic)), ("others", self._dev(loop))):
                if dev is None:
                    continue
                chans = min(2, dev["channels"])
                w = writers_for(ch, dev["rate"], chans)

                def cb(in_data, frame_count, time_info, status, _w=w):
                    _w.write(in_data)
                    return (None, pyaudio.paContinue)

                st = pa.open(format=pyaudio.paInt16, channels=chans, rate=dev["rate"], input=True,
                             input_device_index=dev["index"], frames_per_buffer=1024, stream_callback=cb)
                st.start_stream()
                self._streams.append(st)
        except Exception:
            self.stop()
            raise
        if not self._streams:
            self.stop()
            raise ValidationFailed("No microphone or speaker device was found to record from.")

    def stop(self) -> None:
        for st in self._streams:
            try:
                st.stop_stream()
                st.close()
            except Exception:
                pass
        self._streams = []
        if self._pa is not None:
            try:
                self._pa.terminate()
            except Exception:
                pass
            self._pa = None


def default_backend() -> CaptureBackend:
    if os.environ.get("COWORK_DEMO_AUDIO") == "1":
        return DemoBackend()
    try:
        return WasapiBackend()
    except Exception:
        return DemoBackend()


class MeetingRecorder:
    """One recording at a time. States: idle → recording → idle; ``transcribing`` while audio_transcribe runs."""

    def __init__(self, root: Path, settings, backend_factory: Callable[[], CaptureBackend] = default_backend,
                 clock: Callable[[], float] = time.monotonic):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.settings = settings
        self._factory = backend_factory
        self._clock = clock
        self._lock = threading.RLock()
        self.state = "idle"
        self.session: dict | None = None
        self._backend: CaptureBackend | None = None
        self._writers: dict[str, ChannelWriter] = {}
        self._t0 = 0.0
        self._timer: threading.Timer | None = None
        self.last: dict | None = None
        self.transcribing: set[str] = set()
        self.recover()

    def recover(self) -> list[str]:
        """Sessions left 'recording' by a crash: repair their WAV headers so the audio is not lost."""
        fixed = []
        for d in self.root.iterdir() if self.root.is_dir() else []:
            meta_p = d / "session.json"
            try:
                meta = json.loads(meta_p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if meta.get("status") != "recording":
                continue
            lengths = [repair_wav(d / f"{ch}.wav") for ch in CHANNELS if (d / f"{ch}.wav").is_file()]
            meta.update({"status": "recovered", "duration_sec": round(max(lengths or [0]), 1),
                         "files": [str(d / f"{ch}.wav") for ch in CHANNELS if (d / f"{ch}.wav").is_file()]})
            self._write_meta(d, meta)
            fixed.append(d.name)
            log.warning("recovered meeting recording %s after an unexpected stop", d.name)
        return fixed

    # ---------------- settings ----------------
    def _cfg(self) -> dict:
        try:
            return self.settings.get("meetings", {}) or {}
        except Exception:
            return {}

    def max_minutes(self) -> int:
        try:
            return max(1, int(self._cfg().get("max_minutes") or DEFAULT_MAX_MINUTES))
        except (TypeError, ValueError):
            return DEFAULT_MAX_MINUTES

    # ---------------- devices / status ----------------
    def devices(self) -> dict:
        try:
            b = self._backend or self._factory()
            d = b.devices()
            return {"mode": b.mode, "available": bool(d.get("microphone") or d.get("loopback")), **d,
                    "reason": None if (d.get("microphone") or d.get("loopback")) else "No audio devices found"}
        except Exception as e:
            log.exception("audio devices")
            return {"mode": "none", "available": False, "microphone": None, "loopback": None, "reason": str(e)}

    def elapsed(self) -> float:
        return round(self._clock() - self._t0, 1) if self.state == "recording" else 0.0

    def status(self) -> dict:
        with self._lock:
            state = self.state if self.state == "recording" or not self.transcribing else "transcribing"
            s = self.session or {}
            return {"state": state, "session_id": s.get("session_id"), "started_at": s.get("started_at"),
                    "elapsed_sec": self.elapsed(), "max_minutes": self.max_minutes(),
                    "mode": s.get("mode"), "last": self.last}

    # ---------------- start / stop ----------------
    def start(self, title: str | None = None) -> dict:
        with self._lock:
            if self.state == "recording":
                raise ValidationFailed("A meeting is already being recorded.")
            if shutil.disk_usage(self.root).free < MIN_FREE_BYTES:
                raise ValidationFailed("Not enough free disk space to record (at least 500 MB is needed).")
            sid = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
            folder = self.root / sid
            folder.mkdir(parents=True)
            backend: CaptureBackend | None = None
            self._writers = {}
            self._t0 = self._clock()

            def writers_for(ch: str, rate: int, chans: int) -> ChannelWriter:
                w = ChannelWriter(folder / f"{ch}.wav", rate, chans, clock=self._clock)
                w.t0 = self._t0
                self._writers[ch] = w
                return w

            try:
                backend = self._factory()
                backend.start(writers_for)
            except Exception as e:
                for w in self._writers.values():
                    w.close()
                shutil.rmtree(folder, ignore_errors=True)
                if isinstance(e, ValidationFailed):
                    raise
                raise ValidationFailed(f"Could not start recording: {e}") from e
            self._backend = backend
            self.state = "recording"
            self.session = {"session_id": sid, "started_at": now_iso(), "title": (title or "").strip()[:120],
                            "mode": backend.mode, "folder": str(folder)}
            self._write_meta(folder, {**self.session, "status": "recording"})
            # safety stop so a forgotten recording cannot fill the disk
            self._timer = threading.Timer(self.max_minutes() * 60, self._auto_stop)
            self._timer.daemon = True
            self._timer.start()
            log.info("meeting recording started %s (%s)", sid, backend.mode)
            return {"session_id": sid, "started_at": self.session["started_at"], "folder": str(folder),
                    "mode": backend.mode, "channels": sorted(self._writers)}

    def _auto_stop(self) -> None:
        try:
            if self.state == "recording":
                self.stop(auto=True)
        except Exception:
            log.exception("auto stop")

    def stop(self, auto: bool = False) -> dict:
        with self._lock:
            if self.state != "recording" or not self.session:
                raise ValidationFailed("No meeting is being recorded.")
            if self._timer:
                self._timer.cancel()
                self._timer = None
            duration = self._clock() - self._t0
            try:
                if self._backend:
                    self._backend.stop()
            finally:
                for w in self._writers.values():
                    w.close(duration)  # pad both channels to the same length
            folder = Path(self.session["folder"])
            files = [str(folder / f"{ch}.wav") for ch in CHANNELS if (folder / f"{ch}.wav").is_file()]
            out = {**self.session, "stopped_at": now_iso(), "duration_sec": round(duration, 1), "files": files,
                   "auto_stopped": auto, "status": "recorded"}
            self._write_meta(folder, out)
            self.state = "idle"
            self.session = None
            self._backend = None
            self._writers = {}
            self.last = out
            log.info("meeting recording stopped %s after %.0f s", out["session_id"], duration)
            return out

    def shutdown(self) -> None:
        if self.state == "recording":
            try:
                self.stop(auto=True)
            except Exception:
                log.exception("stop on shutdown")

    # ---------------- sessions ----------------
    @staticmethod
    def _write_meta(folder: Path, meta: dict) -> None:
        (folder / "session.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")

    def folder(self, sid: str) -> Path:
        p = (self.root / sid).resolve()
        if p.parent != self.root.resolve() or not p.is_dir():
            raise NotFound("Unknown recording")
        return p

    def sessions(self, limit: int = 20) -> list[dict]:
        out = []
        for d in sorted((p for p in self.root.iterdir() if p.is_dir()), reverse=True)[:limit]:
            try:
                meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {"session_id": d.name, "folder": str(d)}
            meta["has_transcript"] = (d / "transcript.md").is_file()
            meta["has_audio"] = any((d / f"{ch}.wav").is_file() for ch in CHANNELS)
            out.append(meta)
        return out

    def delete(self, sid: str) -> None:
        if self.session and self.session.get("session_id") == sid:
            raise ValidationFailed("Stop the recording first.")
        shutil.rmtree(self.folder(sid))
