"""Filesystem locations used by the backend (SPEC §3)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "StarDesk"
LEGACY_APP_NAME = "CoworkDesktop"  # v1.0–v1.2 data folder, migrated on first start (SPEC §19)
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
    else:
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) if IS_WINDOWS else \
            Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        p = base / APP_NAME
        migrate_legacy(base / LEGACY_APP_NAME, p)
    p.mkdir(parents=True, exist_ok=True)
    return p


def migrate_legacy(old: Path, new: Path) -> bool:
    """Move the pre-rename data folder (settings, history, models, chats) to the new name, once."""
    if new.exists() or not old.is_dir():
        return False
    try:
        old.rename(new)
    except OSError:
        import shutil

        try:
            shutil.copytree(old, new)
        except OSError:
            return False
    try:
        (new / "MIGRATED_FROM.txt").write_text(f"Data moved from {old} when Cowork Desktop became Star Desk.\n",
                                                encoding="utf-8")
    except OSError:
        pass
    return True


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
