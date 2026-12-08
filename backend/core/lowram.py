"""Low-RAM housekeeping (SPEC §27.3): heavy models load lazily and are released after a few idle minutes.

Each heavy resource (RapidOCR, faster-whisper, the RAG embedder) registers a ``release`` callback and calls
``touch(name)`` whenever it is used. A background watcher calls ``sweep()`` every 30 s, which releases resources idle
for ``RELEASE_AFTER_S`` and asks the llama manager to unload an idle local model."""
from __future__ import annotations

import gc
import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

RELEASE_AFTER_S = 5 * 60
_lock = threading.Lock()
_release: dict[str, Callable[[], bool]] = {}
_last: dict[str, float] = {}
_loaded: set[str] = set()


def register(name: str, release: Callable[[], bool]) -> None:
    """``release()`` frees the resource and returns True if something was actually freed."""
    with _lock:
        _release[name] = release


def touch(name: str) -> None:
    with _lock:
        _last[name] = time.time()
        _loaded.add(name)


def loaded() -> list[str]:
    with _lock:
        return sorted(_loaded)


def sweep(now: float | None = None, idle_s: float = RELEASE_AFTER_S) -> list[str]:
    now = time.time() if now is None else now
    with _lock:
        due = [n for n in _loaded if now - _last.get(n, now) >= idle_s and n in _release]
    freed = []
    for n in due:
        try:
            if _release[n]():
                freed.append(n)
        except Exception as e:  # never let housekeeping crash the app
            log.warning("releasing %s failed: %s", n, e)
        with _lock:
            _loaded.discard(n)
    if freed:
        gc.collect()
        log.info("released idle models to save memory: %s", ", ".join(freed))
    return freed


class Watcher:
    def __init__(self, llama=None, interval_s: float = 30.0):
        self.llama, self.interval_s = llama, interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self, now: float | None = None) -> None:
        sweep(now)
        if self.llama is not None:
            self.llama.check_idle(now)

    def start(self) -> None:
        if self._thread:
            return

        def loop() -> None:
            while not self._stop.wait(self.interval_s):
                try:
                    self.tick()
                except Exception as e:
                    log.warning("low-RAM watcher: %s", e)

        self._thread = threading.Thread(target=loop, name="lowram", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
