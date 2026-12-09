"""Voice dictation (SPEC §33.2): push-to-talk audio from the chat box or the Quick-Prompt bar → text, with the
local Whisper model. Offline; the audio is written to a temporary file, transcribed and deleted at once."""
from __future__ import annotations

import tempfile
import time
from pathlib import Path

from core.errors import CoworkError, ValidationFailed
from core.paths import data_dir

MAX_BYTES = 25 * 1024 * 1024  # about 25 minutes of opus
EXT_FOR = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/wav": ".wav", "audio/x-wav": ".wav",
           "audio/mpeg": ".mp3", "audio/mp4": ".m4a"}


class NoSpeechModel(CoworkError):
    code = "NO_SPEECH_MODEL"
    status = 409


def transcribe_bytes(settings, body: bytes, content_type: str | None, language: str | None = None) -> dict:
    from llm.speech_models import active_speech_model
    from tools import audio

    if not body:
        raise ValidationFailed("No audio was recorded")
    if len(body) > MAX_BYTES:
        raise ValidationFailed("The recording is too long for dictation (25 MB); use Record meeting instead")
    if not audio.engine_available():
        raise NoSpeechModel(audio.NO_ENGINE)
    model = active_speech_model(settings)
    if model is None:
        raise NoSpeechModel(audio.NO_MODEL)
    ext = EXT_FOR.get((content_type or "").split(";")[0].strip().lower(), ".webm")
    tmp_dir = data_dir() / "dictation"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(suffix=ext, dir=tmp_dir)
    path = Path(name)
    t0 = time.monotonic()
    try:
        with open(fd, "wb") as f:
            f.write(body)
        segments, info = audio.TRANSCRIBER(model, path, language or None)
        text = " ".join((t or "").strip() for _, _, t in segments).strip()
    finally:
        path.unlink(missing_ok=True)
    return {"text": " ".join(text.split()), "duration": info.get("duration"), "language": info.get("language"),
            "seconds": round(time.monotonic() - t0, 2), "model": model.name}
