"""Filesystem locations used by the backend (SPEC §3)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "CoworkDesktop"
IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = bool(getattr(sys, "frozen", False))

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent


def is_dev() -> bool:
    return os.environ.get("COWORK_DEV") == "1"


def data_dir() -> Path:
    env = os.environ.get("COWORK_DATA_DIR")
    if env:
        p = Path(env)
    elif is_dev():
        p = REPO_ROOT / ".devdata"
    elif IS_WINDOWS:
        p = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
    else:
        p = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def resources_dir() -> Path:
    """Directory containing ``bin/`` (llama-server) — Electron's ``process.resourcesPath`` when packaged."""
    env = os.environ.get("COWORK_RESOURCES_DIR")
    if env:
        return Path(env)
    if IS_FROZEN:
        # resources/backend/cowork-backend.exe -> resources/
        return Path(sys.executable).resolve().parent.parent
    return REPO_ROOT / "resources"


def default_models_dir() -> Path:
    if is_dev() and not os.environ.get("COWORK_DATA_DIR"):
        p = REPO_ROOT / "models"
    else:
        p = data_dir() / "models"
    p.mkdir(parents=True, exist_ok=True)
    return p


def logs_dir() -> Path:
    p = data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def extra_model_search_dirs() -> list[Path]:
    """Read-only places where pre-seeded .gguf files may live (air-gapped installs, SPEC §11.4)."""
    out: list[Path] = []
    res = resources_dir()
    for cand in (res / "models", res.parent / "models", REPO_ROOT / "models"):
        if cand.is_dir() and cand not in out:
            out.append(cand)
    return out
