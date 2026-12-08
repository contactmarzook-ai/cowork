"""Desktop notifications (SPEC §20.2): an in-memory hub the UI polls or streams (``/api/events``)."""
from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone


class NotificationHub:
    def __init__(self, keep: int = 200):
        self._items: deque[dict] = deque(maxlen=keep)
        self._next = 1
        self._cond = threading.Condition()

    def publish(self, kind: str, title: str, body: str = "", thread_id: str | None = None, **extra) -> dict:
        with self._cond:
            n = {"id": self._next, "kind": kind, "title": title[:200], "body": body[:500], "thread_id": thread_id,
                 "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **extra}
            self._next += 1
            self._items.append(n)
            self._cond.notify_all()
            return n

    def since(self, after: int = 0) -> list[dict]:
        with self._cond:
            return [dict(n) for n in self._items if n["id"] > after]

    @property
    def last_id(self) -> int:
        with self._cond:
            return self._next - 1

    def wait(self, after: int, timeout: float) -> list[dict]:
        """Block until something newer than ``after`` arrives (or the timeout passes)."""
        with self._cond:
            self._cond.wait_for(lambda: self._next - 1 > after, timeout=timeout)
        return self.since(after)
