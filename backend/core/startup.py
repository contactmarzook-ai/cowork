"""Startup progress markers for the splash screen (SPEC §28).

The backend prints one ``@@startup <step>`` line on stdout per phase; Electron parses them to move the splash
progress bar. Steps, in order: boot → imports → data → services (then Electron sees /health answer = ready)."""
from __future__ import annotations

import os
import sys
import time

STEPS = ("boot", "imports", "data", "services")
MARKER = "@@startup"


def step(name: str) -> None:
    if name not in STEPS:
        raise ValueError(name)
    try:
        sys.stdout.write(f"{MARKER} {name}\n")
        sys.stdout.flush()
    except (OSError, ValueError):  # no console (pythonw) — the splash just uses its timer
        pass


def test_delay() -> None:
    """``COWORK_STARTUP_DELAY=<seconds>`` slows each phase down (dev/tests only: splash screenshots and slow-start UI)."""
    try:
        d = float(os.environ.get("COWORK_STARTUP_DELAY") or 0)
    except ValueError:
        d = 0
    if d > 0:
        time.sleep(min(d, 60))
