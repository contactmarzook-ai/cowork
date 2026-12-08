"""Speech-to-text models for ``audio_transcribe`` (faster-whisper / CTranslate2 folders, SPEC §22.2).

They live in ``<models>/whisper/<id>/`` next to the .gguf chat models and are managed in Settings → Models."""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import uuid
from pathlib import Path

import httpx
from send2trash import send2trash

from core.errors import Conflict, NotFound, ValidationFailed
from core.settings import Settings

log = logging.getLogger(__name__)

SPEECH_FILES = ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]
SPEECH_CATALOG = [
    {"id": "whisper-base.en", "name": "Whisper base.en (English)", "repo": "Systran/faster-whisper-base.en",
     "size_bytes": 145_000_000, "recommended": True,
     "description": "Meeting recordings → text. Fast on laptop CPUs (about 3× faster than real time)."},
    {"id": "whisper-small.en", "name": "Whisper small.en (English, more accurate)",
     "repo": "Systran/faster-whisper-small.en", "size_bytes": 484_000_000, "recommended": False,
     "description": "Better with accents and noisy rooms. About 3× slower than base.en."},
    {"id": "whisper-base", "name": "Whisper base (multilingual)", "repo": "Systran/faster-whisper-base",
     "size_bytes": 145_000_000, "recommended": False,
     "description": "Hindi and other languages; detects the language automatically."},
]


def speech_dir(settings: Settings) -> Path:
    d = settings.models_dir() / "whisper"
    d.mkdir(parents=True, exist_ok=True)
    return d


def is_speech_model(d: Path) -> bool:
    return d.is_dir() and (d / "model.bin").is_file() and (d / "config.json").is_file()


def installed_speech(settings: Settings) -> list[dict]:
    d = settings.models_dir() / "whisper"
    if not d.is_dir():
        return []
    active = settings.get("audio.whisper_model")
    out = []
    for p in sorted(d.iterdir()):
        if is_speech_model(p):
            size = sum(f.stat().st_size for f in p.iterdir() if f.is_file())
            out.append({"id": p.name, "size_bytes": size, "path": str(p), "active": p.name == active})
    if out and not any(m["active"] for m in out):
        out[0]["active"] = True  # the first installed model is used until the user picks one
    return out


def active_speech_model(settings: Settings) -> Path | None:
    for m in installed_speech(settings):
        if m["active"]:
            return Path(m["path"])
    return None


class SpeechModelsMixin:
    """Mixed into ``ModelManager``: uses its ``settings``, ``downloads``, ``_cancel`` and ``_hf_base``."""

    settings: Settings
    downloads: dict
    _cancel: dict

    def _hf_base(self) -> str:  # provided by ModelManager
        raise NotImplementedError

    def speech_overview(self) -> dict:
        have = {m["id"] for m in installed_speech(self.settings)}
        try:
            import importlib.util

            engine = importlib.util.find_spec("faster_whisper") is not None
        except Exception:
            engine = False
        return {"installed": installed_speech(self.settings), "engine_available": engine,
                "catalog": [{**c, "installed": c["id"] in have} for c in SPEECH_CATALOG],
                "dir": str(speech_dir(self.settings))}


    def start_speech_download(self, catalog_id: str) -> str:
        entry = next((c for c in SPEECH_CATALOG if c["id"] == catalog_id), None)
        if not entry:
            raise NotFound(f"Unknown speech model {catalog_id}")
        for d in self.downloads.values():
            if d["catalog_id"] == catalog_id and d["state"] in ("downloading", "verifying"):
                return d["id"]
        did = "dl_" + uuid.uuid4().hex[:10]
        self.downloads[did] = {"id": did, "catalog_id": catalog_id, "file": entry["id"], "state": "downloading",
                               "bytes": 0, "total": entry.get("size_bytes"), "speed_bps": 0, "error": None}
        self._cancel[did] = threading.Event()
        threading.Thread(target=self._download_speech, args=(did, entry), daemon=True, name=f"download-{did}").start()
        return did


    def _download_speech(self, did: str, entry: dict) -> None:
        """Fetch the model's few files into ``<id>.part/`` and rename the folder when all are there."""
        st = self.downloads[did]
        cancel = self._cancel[did]
        dest = speech_dir(self.settings) / entry["id"]
        part = dest.with_name(dest.name + ".part")
        try:
            from urllib.parse import urlparse

            part.mkdir(parents=True, exist_ok=True)
            loopback = urlparse(self._hf_base()).hostname in ("127.0.0.1", "localhost", "::1")
            with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30, read=120), trust_env=not loopback) as client:
                done_bytes = 0
                t0 = time.time()
                for name in SPEECH_FILES:
                    url = f"{self._hf_base()}/{entry['repo']}/resolve/main/{name}"
                    target = part / name
                    for attempt in range(5):
                        try:
                            with client.stream("GET", url) as r:
                                r.raise_for_status()
                                with open(target, "wb") as fh:
                                    got = 0
                                    for chunk in r.iter_bytes(1024 * 1024):
                                        if cancel.is_set():
                                            raise InterruptedError
                                        fh.write(chunk)
                                        got += len(chunk)
                                        st["bytes"] = done_bytes + got
                                        dt = time.time() - t0
                                        if dt > 1:
                                            st["speed_bps"] = int(st["bytes"] / dt)
                            done_bytes += target.stat().st_size
                            break
                        except (httpx.TransportError, httpx.RemoteProtocolError) as e:
                            log.warning("speech model download attempt %s failed: %s", attempt + 1, e)
                            if attempt == 4:
                                raise
                            time.sleep(2 * (attempt + 1))
            st["state"] = "verifying"
            json.loads((part / "config.json").read_text(encoding="utf-8"))
            if (part / "model.bin").stat().st_size < 1024 * 1024:
                raise ValueError("Downloaded speech model is incomplete. Please retry.")
            if dest.exists():
                shutil.rmtree(dest)
            os.replace(part, dest)
            st["state"] = "done"
            st["model"] = {"id": dest.name, "path": str(dest)}
            if not self.settings.get("audio.whisper_model"):
                self.settings.update({"audio": {"whisper_model": dest.name}})
        except InterruptedError:
            st["state"] = "cancelled"
            shutil.rmtree(part, ignore_errors=True)
        except Exception as e:
            log.exception("speech model download failed")
            shutil.rmtree(part, ignore_errors=True)
            st["state"], st["error"] = "error", str(e) or e.__class__.__name__


    def import_speech(self, src: str) -> dict:
        """Air-gapped installs: copy a faster-whisper model folder (config.json + model.bin + tokenizer)."""
        p = Path(src).expanduser()
        if not is_speech_model(p):
            raise ValidationFailed("Pick a folder that contains a faster-whisper model (config.json and model.bin).")
        dest = speech_dir(self.settings) / p.name
        if dest.resolve() != p.resolve():
            if dest.exists():
                raise Conflict(f"A speech model named {p.name} is already installed")
            tmp = dest.with_name(dest.name + ".part")
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.copytree(p, tmp)
            os.replace(tmp, dest)
        if not self.settings.get("audio.whisper_model"):
            self.settings.update({"audio": {"whisper_model": dest.name}})
        return {"id": dest.name, "path": str(dest)}


    def activate_speech(self, model_id: str) -> dict:
        d = speech_dir(self.settings) / Path(model_id).name
        if not is_speech_model(d):
            raise NotFound(f"Speech model {model_id} is not installed")
        self.settings.update({"audio": {"whisper_model": d.name}})
        return {"id": d.name}


    def delete_speech(self, model_id: str) -> None:
        d = speech_dir(self.settings) / Path(model_id).name
        if not is_speech_model(d):
            raise NotFound(f"Speech model {model_id} is not installed")
        send2trash(str(d))
        if self.settings.get("audio.whisper_model") == d.name:
            self.settings.update({"audio": {"whisper_model": None}})
