"""Offline speech-to-text: ``audio_transcribe`` (SPEC §22.2).

faster-whisper (CTranslate2, CPU int8) with a small Whisper model the user downloads in Settings → Models.
Nothing leaves the PC. Transcripts are cached in ``%APPDATA%\\StarDesk\\transcripts`` (a read-only sandbox
root), so asking about the same recording again is instant and other tools can read the full text.
"""
from __future__ import annotations

import hashlib
import importlib.util
import logging
import threading
from pathlib import Path
from typing import Callable, Iterator, Optional

from pydantic import BaseModel, Field

from core.paths import data_dir
from llm.speech_models import active_speech_model
from tools.base import ToolContext, ToolResult, tool
from tools.preview import text_preview

log = logging.getLogger(__name__)

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg"}
MODEL_TEXT_CHARS = 12000  # transcript text handed to the model; the full text is in the saved .txt
NO_MODEL = ("No speech model is installed yet. Open Settings → Models → Speech-to-text and download "
            "'Whisper base.en' (about 145 MB), then try again.")
NO_ENGINE = "Speech-to-text is not available in this build (faster-whisper is missing)."

# (start_s, end_s, text) segments plus info; replaced in tests with a fake backend
Segment = tuple[float, float, str]
Transcriber = Callable[[Path, Path, Optional[str]], tuple[Iterator[Segment], dict]]

_models: dict[str, object] = {}
_lock = threading.Lock()


def engine_available() -> bool:
    try:
        return importlib.util.find_spec("faster_whisper") is not None
    except Exception:
        return False


def whisper_transcribe(model_dir: Path, audio: Path, language: str | None) -> tuple[Iterator[Segment], dict]:
    """The real backend: CPU, int8, voice-activity filter on (skips long silences in meetings)."""
    from faster_whisper import WhisperModel

    key = str(model_dir)
    with _lock:
        model = _models.get(key)
        if model is None:
            _models.clear()  # keep one model in memory
            model = WhisperModel(key, device="cpu", compute_type="int8")
            _models[key] = model
    segments, info = model.transcribe(str(audio), language=language or None, beam_size=1, vad_filter=True)
    return ((s.start, s.end, s.text) for s in segments), {"duration": float(info.duration or 0),
                                                          "language": info.language}


TRANSCRIBER: Transcriber = whisper_transcribe


TRANSCRIPTS_DIR: Path | None = None  # set by the app container (also a read-only sandbox root)


def transcripts_dir() -> Path:
    d = TRANSCRIPTS_DIR or data_dir() / "transcripts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def stamp(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _cache_path(audio: Path, model_dir: Path, language: str | None) -> Path:
    st = audio.stat()
    key = f"{audio.resolve()}|{st.st_size}|{int(st.st_mtime)}|{model_dir.name}|{language or ''}"
    return transcripts_dir() / f"{audio.stem[:60]}_{hashlib.sha1(key.encode()).hexdigest()[:10]}.txt"


class TranscribeArgs(BaseModel):
    path: str = Field(..., description="Audio file (.mp3 .wav .m4a .ogg)")
    language: Optional[str] = Field(None, description="e.g. en, hi; default auto")


@tool("audio_transcribe", tier=1, risk="read", group="audio",
      summarize=lambda a: f"Transcribe {Path(a.path).name}")
def audio_transcribe(ctx: ToolContext, a: TranscribeArgs) -> ToolResult:
    """Transcribe a meeting/voice recording offline into timestamped text. Use the text for minutes, action items or emails."""
    p = ctx.path(a.path, must_exist=True)
    if p.is_dir() or p.suffix.lower() not in AUDIO_EXTS:
        return ToolResult(False, f"{p.name} is not a supported audio file (.mp3, .wav, .m4a, .ogg).")
    model_dir = active_speech_model(ctx.settings)
    if model_dir is None:
        return ToolResult(False, NO_MODEL, data={"needs_model": True})
    if TRANSCRIBER is whisper_transcribe and not engine_available():
        return ToolResult(False, NO_ENGINE)
    lang = (a.language or "").strip().lower()[:5] or None
    cache = _cache_path(p, model_dir, lang)
    if cache.is_file():
        text = cache.read_text(encoding="utf-8")
        return _result(p, cache, text, None, None, cached=True)
    if ctx.progress_cb:
        ctx.progress_cb(f"Loading speech model {model_dir.name}…", None)
    try:
        segments, info = TRANSCRIBER(model_dir, p, lang)
        duration = float(info.get("duration") or 0)
        lines: list[str] = []
        last_pct = -1.0
        for start, end, seg in segments:
            if ctx.cancel is not None and ctx.cancel.is_set():
                raise InterruptedError
            seg = (seg or "").strip()
            if seg:
                lines.append(f"[{stamp(start)}] {seg}")
            if ctx.progress_cb and duration > 0:
                pct = min(0.99, end / duration)
                if pct - last_pct >= 0.02:
                    last_pct = pct
                    ctx.progress_cb(f"Transcribing {p.name} — {stamp(end)} of {stamp(duration)}", pct)
    except InterruptedError:
        raise
    except Exception as e:  # unreadable/corrupt audio, model load failure
        log.exception("transcription failed")
        return ToolResult(False, f"Could not transcribe {p.name}: {e}")
    text = "\n".join(lines)
    cache.write_text(text, encoding="utf-8")
    return _result(p, cache, text, duration, info.get("language"), cached=False)


def _result(p: Path, cache: Path, text: str, duration: float | None, language: str | None,
            cached: bool) -> ToolResult:
    n = text.count("\n") + 1 if text else 0
    if not text:
        return ToolResult(True, f"No speech found in {p.name}.", data={"path": str(p), "text": ""},
                          preview=text_preview("(no speech detected)", str(p), source="audio"))
    trunc = len(text) > MODEL_TEXT_CHARS
    summary = f"Transcribed {p.name}: {n} segment(s)" + (f", {stamp(duration)} long" if duration else "") + \
              (" (from cache)" if cached else "") + (f". Full text: {cache}" if trunc else "")
    data = {"path": str(p), "transcript_file": str(cache), "language": language,
            "text": text[:MODEL_TEXT_CHARS], "truncated": trunc}
    return ToolResult(True, summary, data=data, preview=text_preview(text, str(p), source="audio"))
