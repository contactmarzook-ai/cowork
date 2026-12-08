"""Model management: installed .gguf files, import, Hugging Face downloads (SPEC §4.5)."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from send2trash import send2trash

from core.errors import Conflict, NotFound, ValidationFailed
from core.paths import extra_model_search_dirs
from core.settings import Settings
from llm.llama_manager import LlamaManager
from llm.speech_models import SpeechModelsMixin

log = logging.getLogger(__name__)

CATALOG_PATH = Path(__file__).with_name("catalog.json")
MIN_MODEL_BYTES = 50 * 1024 * 1024
_QUANT_RE = re.compile(r"(IQ\d_[A-Z]+|Q\d_K_[A-Z]+|Q\d_K|Q\d_\d|Q\d|F16|BF16|F32)", re.IGNORECASE)
_PARAMS_RE = re.compile(r"(\d+(?:\.\d+)?)[bB](?![a-zA-Z])")


def load_catalog() -> list[dict]:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def is_gguf(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"GGUF"
    except OSError:
        return False


def model_info(path: Path, active: str | None) -> dict:
    name = path.name
    q = _QUANT_RE.search(name)
    pm = _PARAMS_RE.search(name)
    return {"file": name, "size_bytes": path.stat().st_size, "quant": q.group(1).upper() if q else None,
            "params": (pm.group(1) + "B") if pm else None, "active": name == active, "path": str(path)}


class ModelManager(SpeechModelsMixin):
    def __init__(self, settings: Settings, llama: LlamaManager):
        self.settings = settings
        self.llama = llama
        self.downloads: dict[str, dict[str, Any]] = {}
        self._cancel: dict[str, threading.Event] = {}

    # ---- listing -------------------------------------------------------
    def installed(self) -> list[dict]:
        active = self.settings.get("llm.local.model_file")
        d = self.settings.models_dir()
        return [model_info(p, active) for p in sorted(d.glob("*.gguf")) if p.is_file()]

    def importable(self) -> list[str]:
        """Pre-seeded .gguf files found next to the installer / app (air-gapped installs)."""
        found: list[str] = []
        own = self.settings.models_dir().resolve()
        for d in extra_model_search_dirs():
            if d.resolve() == own:
                continue
            found += [str(p) for p in d.glob("*.gguf") if p.is_file()]
        return found

    def overview(self) -> dict:
        installed = {m["file"] for m in self.installed()}
        catalog = [{**c, "installed": c["file"] in installed} for c in load_catalog()]
        return {"active": self.settings.get("llm.local.model_file"), "models_dir": str(self.settings.models_dir()),
                "installed": self.installed(), "catalog": catalog, "importable": self.importable(),
                "llama": self.llama.status()}

    # ---- import / delete / activate -----------------------------------
    def import_file(self, src: str, mode: str = "copy") -> dict:
        p = Path(src).expanduser()
        if not p.is_file():
            raise NotFound(f"File not found: {src}")
        if p.suffix.lower() != ".gguf" or not is_gguf(p):
            raise ValidationFailed("Not a GGUF model file")
        if p.stat().st_size < MIN_MODEL_BYTES:
            raise ValidationFailed("File is too small to be a model")
        dest = self.settings.models_dir() / p.name
        if dest.resolve() != p.resolve():
            tmp = dest.with_suffix(".gguf.part")
            if mode == "move":
                shutil.move(str(p), str(tmp))
            else:
                shutil.copyfile(p, tmp)
            os.replace(tmp, dest)
        if not self.settings.get("llm.local.model_file"):
            self.activate(dest.name)
        return model_info(dest, self.settings.get("llm.local.model_file"))

    def activate(self, file: str) -> dict:
        path = self.settings.models_dir() / Path(file).name
        if not path.is_file():
            raise NotFound(f"Model {file} is not installed")
        self.settings.update({"llm": {"local": {"model_file": path.name}}})
        self.llama.restart_async()
        return {"state": "starting", "model": path.name}

    def delete(self, file: str) -> None:
        path = self.settings.models_dir() / Path(file).name
        if not path.is_file():
            raise NotFound(f"Model {file} is not installed")
        if path.name == self.settings.get("llm.local.model_file") and self.llama.state in ("ready", "starting"):
            raise Conflict("This model is active. Switch to another model first.")
        send2trash(str(path))
        if path.name == self.settings.get("llm.local.model_file"):
            self.settings.update({"llm": {"local": {"model_file": None}}})

    # ---- downloads -----------------------------------------------------
    def _hf_base(self) -> str:
        return (self.settings.get("hf_endpoint") or os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")

    def start_download(self, catalog_id: str) -> str:
        entry = next((c for c in load_catalog() if c["id"] == catalog_id), None)
        if not entry:
            raise NotFound(f"Unknown catalog model {catalog_id}")
        for d in self.downloads.values():
            if d["catalog_id"] == catalog_id and d["state"] in ("downloading", "verifying"):
                return d["id"]
        did = "dl_" + uuid.uuid4().hex[:10]
        self.downloads[did] = {"id": did, "catalog_id": catalog_id, "file": entry["file"], "state": "downloading",
                               "bytes": 0, "total": entry.get("size_bytes"), "speed_bps": 0, "error": None}
        self._cancel[did] = threading.Event()
        threading.Thread(target=self._download, args=(did, entry), daemon=True, name=f"download-{did}").start()
        return did

    def cancel_download(self, did: str) -> None:
        if did not in self.downloads:
            raise NotFound("Unknown download")
        self._cancel[did].set()

    def download_status(self, did: str) -> dict:
        if did not in self.downloads:
            raise NotFound("Unknown download")
        return dict(self.downloads[did])

    def _expected_sha(self, client: httpx.Client, entry: dict) -> str | None:
        try:
            r = client.get(f"{self._hf_base()}/api/models/{entry['repo']}/tree/main", timeout=20)
            for f in r.json():
                if f.get("path") == entry["file"]:
                    return (f.get("lfs") or {}).get("oid")
        except Exception:
            log.info("Could not fetch checksum for %s; size + GGUF header will be verified instead", entry["file"])
        return None

    def _download(self, did: str, entry: dict) -> None:
        st = self.downloads[did]
        cancel = self._cancel[did]
        dest = self.settings.models_dir() / entry["file"]
        part = dest.with_name(dest.name + ".part")
        url = f"{self._hf_base()}/{entry['repo']}/resolve/main/{entry['file']}"
        try:
            from urllib.parse import urlparse

            loopback = urlparse(self._hf_base()).hostname in ("127.0.0.1", "localhost", "::1")
            with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30, read=120),
                              trust_env=not loopback) as client:  # honour corporate proxies for real HF
                expected = self._expected_sha(client, entry)
                for attempt in range(5):
                    have = part.stat().st_size if part.exists() else 0
                    headers = {"Range": f"bytes={have}-"} if have else {}
                    try:
                        with client.stream("GET", url, headers=headers) as r:
                            if r.status_code == 416:  # already complete
                                break
                            r.raise_for_status()
                            if have and r.status_code != 206:
                                have = 0
                            total = int(r.headers.get("content-length", 0)) + have
                            st["total"] = total or st["total"]
                            st["bytes"] = have
                            t0, b0 = time.time(), have
                            with open(part, "ab" if have else "wb") as fh:
                                for chunk in r.iter_bytes(1024 * 1024):
                                    if cancel.is_set():
                                        raise InterruptedError
                                    fh.write(chunk)
                                    st["bytes"] += len(chunk)
                                    dt = time.time() - t0
                                    if dt > 1:
                                        st["speed_bps"] = int((st["bytes"] - b0) / dt)
                        break
                    except (httpx.TransportError, httpx.RemoteProtocolError) as e:
                        log.warning("download attempt %s failed: %s", attempt + 1, e)
                        if attempt == 4:
                            raise
                        time.sleep(2 * (attempt + 1))
            st["state"] = "verifying"
            if not is_gguf(part):
                raise ValueError("Downloaded file is not a valid GGUF model")
            if expected:
                h = hashlib.sha256()
                with open(part, "rb") as fh:
                    for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
                        if cancel.is_set():
                            raise InterruptedError
                        h.update(chunk)
                if h.hexdigest() != expected:
                    part.unlink(missing_ok=True)
                    raise ValueError("Checksum mismatch — the download was corrupted. Please retry.")
            os.replace(part, dest)
            st["state"] = "done"
            st["model"] = model_info(dest, self.settings.get("llm.local.model_file"))
            if not self.settings.get("llm.local.model_file") or self.llama.state in ("no_model", "error"):
                self.activate(dest.name)
        except InterruptedError:
            st["state"] = "cancelled"
            part.unlink(missing_ok=True)
        except Exception as e:
            log.exception("download failed")
            st["state"], st["error"] = "error", str(e) or e.__class__.__name__

