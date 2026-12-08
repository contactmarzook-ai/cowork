"""Offline speech-to-text: ``audio_transcribe`` (SPEC §22.2, meeting folders §26.2).

faster-whisper (CTranslate2, CPU int8) with a small Whisper model the user downloads in Settings → Models.
Nothing leaves the PC. Transcripts are cached in ``%APPDATA%\\StarDesk\\transcripts`` (a read-only sandbox
root), so asking about the same recording again is instant and other tools can read the full text.
"""
from __future__ import annotations

import difflib
import hashlib
import importlib.util
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, Optional

from pydantic import BaseModel, Field

from core import lowram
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
        lowram.touch("whisper")
    segments, info = model.transcribe(str(audio), language=language or None, beam_size=1, vad_filter=True)
    return ((s.start, s.end, s.text) for s in segments), {"duration": float(info.duration or 0),
                                                          "language": info.language}


def release_whisper() -> bool:
    """Drop the speech model (SPEC §27.3); it loads again on the next transcription."""
    with _lock:
        had = bool(_models)
        _models.clear()
    return had


lowram.register("whisper", release_whisper)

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


# ---------------------------------------------------------------------------
# live meeting recordings: a folder with me.wav (microphone) + others.wav (speakers) — SPEC §26.2
# ---------------------------------------------------------------------------
MEETING_CHANNELS = (("me", "Me"), ("others", "Others"))
JOIN_GAP_S = 2.0      # same speaker, pauses shorter than this → one line
ECHO_RATIO = 0.75     # a mic segment this similar to an overlapping speaker segment is speaker echo
LabeledSegment = tuple[float, float, str, str]


def is_meeting_folder(p: Path) -> bool:
    return p.is_dir() and any((p / f"{ch}.wav").is_file() for ch, _ in MEETING_CHANNELS)


def _norm(t: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() else " " for c in t).split())


def merge_segments(me: list[Segment], others: list[Segment]) -> list[LabeledSegment]:
    """Interleave both channels by start time, labelled ``Me`` / ``Others``.

    Without headphones the microphone also hears the speakers, so a ``Me`` segment that overlaps an ``Others``
    segment with nearly the same words is dropped as echo. Consecutive lines of the same speaker separated by a
    short pause are joined.
    """
    oth = [(a, b, t.strip(), "Others") for a, b, t in others if (t or "").strip()]
    keep_me = []
    for a, b, t in me:
        t = (t or "").strip()
        if not t:
            continue
        nt = _norm(t)
        echo = any(oa < b + 0.5 and a < ob + 0.5 and difflib.SequenceMatcher(None, nt, _norm(ot)).ratio() >= ECHO_RATIO
                   for oa, ob, ot, _ in oth)
        if not echo:
            keep_me.append((a, b, t, "Me"))
    merged: list[LabeledSegment] = []
    for seg in sorted(keep_me + oth, key=lambda x: (x[0], x[1])):
        if merged and merged[-1][3] == seg[3] and seg[0] - merged[-1][1] < JOIN_GAP_S:
            a, _, t, who = merged[-1]
            merged[-1] = (a, max(seg[1], merged[-1][1]), f"{t} {seg[2]}", who)
        else:
            merged.append(seg)
    return merged


def format_meeting(merged: list[LabeledSegment]) -> str:
    return "\n".join(f"[{stamp(a)}] [{who}] {t}" for a, _, t, who in merged)


def _transcribe_meeting(ctx: ToolContext, folder: Path, model_dir: Path, lang: str | None) -> ToolResult:
    out = folder / "transcript.md"
    wavs = [(ch, label, folder / f"{ch}.wav") for ch, label in MEETING_CHANNELS if (folder / f"{ch}.wav").is_file()]
    if out.is_file() and (not wavs or all(out.stat().st_mtime >= w.stat().st_mtime for _, _, w in wavs)):
        text = out.read_text(encoding="utf-8")
        return _meeting_result(folder, out, text, cached=True)
    if not wavs:
        return ToolResult(False, f"{folder.name} has no recording to transcribe.")
    durations = {}
    for ch, _, w in wavs:
        try:
            import wave

            with wave.open(str(w), "rb") as f:
                durations[ch] = f.getnframes() / float(f.getframerate() or 1)
        except Exception:
            durations[ch] = 0.0
    total = sum(durations.values()) or 1.0
    done = 0.0
    per: dict[str, list[Segment]] = {"me": [], "others": []}
    if ctx.progress_cb:
        ctx.progress_cb(f"Loading speech model {model_dir.name}…", None)
    last_pct = -1.0
    try:
        for ch, label, w in wavs:
            segs, _info = TRANSCRIBER(model_dir, w, lang)
            for start, end, seg in segs:
                if ctx.cancel is not None and ctx.cancel.is_set():
                    raise InterruptedError
                per[ch].append((start, end, seg))
                if ctx.progress_cb:
                    pct = min(0.99, (done + end) / total)
                    if pct - last_pct >= 0.02:
                        last_pct = pct
                        ctx.progress_cb(f"Transcribing the meeting ({label}) — {stamp(end)} of "
                                        f"{stamp(durations[ch])}", pct)
            done += durations[ch]
    except InterruptedError:
        raise
    except Exception as e:
        log.exception("meeting transcription failed")
        return ToolResult(False, f"Could not transcribe the meeting: {e}")
    body = format_meeting(merge_segments(per["me"], per["others"]))
    length = max(durations.values()) if durations else 0
    started = ""
    try:
        started = datetime.strptime(folder.name[:15], "%Y%m%d-%H%M%S").strftime("%d %b %Y %H:%M")
    except ValueError:
        pass
    head = (f"# Meeting transcript{(' — ' + started) if started else ''}\n\n"
            f"Length {stamp(length)}. [Me] = this PC's microphone, [Others] = everyone heard through the speakers.\n\n")
    out.write_text(head + body + "\n", encoding="utf-8")
    deleted = False
    try:
        if (ctx.settings.get("meetings", {}) or {}).get("delete_audio_after") and body:
            for _, _, w in wavs:
                w.unlink(missing_ok=True)
            deleted = True
    except Exception:
        log.exception("deleting meeting audio")
    return _meeting_result(folder, out, head + body, cached=False, deleted=deleted)


def _meeting_result(folder: Path, out: Path, text: str, cached: bool, deleted: bool = False) -> ToolResult:
    lines = [ln for ln in text.splitlines() if ln.startswith("[")]
    if not lines:
        return ToolResult(True, "No speech found in the meeting recording.",
                          data={"path": str(folder), "transcript_file": str(out), "text": ""},
                          preview=text_preview("(no speech detected)", str(out), source="audio"))
    trunc = len(text) > MODEL_TEXT_CHARS
    me = sum(1 for ln in lines if "] [Me] " in ln)
    summary = (f"Transcribed the meeting: {len(lines)} line(s) ({me} from Me, {len(lines) - me} from Others)"
               + (" (from cache)" if cached else "") + f". Transcript: {out}" + (" — audio deleted" if deleted else ""))
    data = {"path": str(folder), "transcript_file": str(out), "text": text[:MODEL_TEXT_CHARS], "truncated": trunc,
            "speakers": ["Me", "Others"]}
    return ToolResult(True, summary, data=data, preview=text_preview(text, str(out), source="audio"))


class TranscribeArgs(BaseModel):
    path: str = Field(..., description="Audio file (.mp3 .wav .m4a .ogg) or a meeting recording folder")
    language: Optional[str] = Field(None, description="e.g. en, hi; default auto")


@tool("audio_transcribe", tier=1, risk="read", group="audio",
      summarize=lambda a: f"Transcribe {Path(a.path).name}")
def audio_transcribe(ctx: ToolContext, a: TranscribeArgs) -> ToolResult:
    """Transcribe a meeting/voice recording offline into timestamped text. Use the text for minutes, action items or emails."""
    p = ctx.path(a.path, must_exist=True)
    if is_meeting_folder(p):
        model_dir = active_speech_model(ctx.settings)
        if model_dir is None:
            return ToolResult(False, NO_MODEL, data={"needs_model": True})
        if TRANSCRIBER is whisper_transcribe and not engine_available():
            return ToolResult(False, NO_ENGINE)
        return _transcribe_meeting(ctx, p, model_dir, (a.language or "").strip().lower()[:5] or None)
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
