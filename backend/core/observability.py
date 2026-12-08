"""Structured JSON-line logs, per-run metrics and the Run Inspector timeline (SPEC §24.2)."""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil

from core.db import Database
from core.errors import NotFound

LOG = logging.getLogger("stardesk.obs")
LOG.setLevel(logging.INFO)  # diagnostics reach backend.jsonl whatever the root level
JSONL_NAME = "backend.jsonl"
JSONL_MAX_BYTES = 5 * 1024 * 1024
JSONL_BACKUPS = 5
OBS_FIELDS = ("run_id", "thread_id", "tool", "latency_ms", "error_code", "event", "source", "status", "model")
TIMELINE_MAX = 400
STARTED_AT = time.time()

SCHEMA = """
CREATE TABLE IF NOT EXISTS run_metrics (
  run_id TEXT PRIMARY KEY, thread_id TEXT, source TEXT, model TEXT, mode TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, tokens_estimated INTEGER NOT NULL DEFAULT 0, tokens_per_sec REAL,
  tool_calls_count INTEGER NOT NULL DEFAULT 0, retries_count INTEGER NOT NULL DEFAULT 0, peak_ram_mb REAL,
  total_ms INTEGER, llm_ms INTEGER, status TEXT, error_trace TEXT, timeline_json TEXT, started_at TEXT, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_run_metrics_thread ON run_metrics(thread_id);
CREATE INDEX IF NOT EXISTS ix_run_metrics_started ON run_metrics(started_at);
"""


# ---------------------------------------------------------------------------
# JSON-line logging
# ---------------------------------------------------------------------------
class JsonLineFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, msg plus run_id/thread_id/tool/latency_ms/error_code."""

    def format(self, record: logging.LogRecord) -> str:
        d: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname, "logger": record.name, "msg": record.getMessage(),
        }
        for k in OBS_FIELDS:
            v = getattr(record, k, None)
            if v is not None:
                d[k] = v
        extra = getattr(record, "obs", None)
        if isinstance(extra, dict):
            for k, v in extra.items():
                d.setdefault(k, v)
        if record.exc_info:
            d["exc"] = "".join(traceback.format_exception(*record.exc_info))[-4000:]
        return json.dumps(d, ensure_ascii=False, default=str)


def setup_jsonl(logs: Path) -> logging.Handler:
    """Add the rotating ``backend.jsonl`` handler (5 × 5 MB) to the root logger, once."""
    root = logging.getLogger()
    for h in root.handlers:
        if getattr(h, "_stardesk_jsonl", False):
            return h
    fh = logging.handlers.RotatingFileHandler(logs / JSONL_NAME, maxBytes=JSONL_MAX_BYTES, backupCount=JSONL_BACKUPS,
                                              encoding="utf-8", delay=True)
    fh.setFormatter(JsonLineFormatter())
    fh._stardesk_jsonl = True  # type: ignore[attr-defined]
    root.addHandler(fh)
    return fh


def event(msg: str, level: int = logging.INFO, **fields: Any) -> None:
    """A structured log line; ``fields`` become top-level JSON keys in backend.jsonl."""
    LOG.log(level, msg, extra={"obs": {k: v for k, v in fields.items() if v is not None}})


# ---------------------------------------------------------------------------
# resource sampling
# ---------------------------------------------------------------------------
def rss_mb(pids: list[int | None]) -> float:
    total = 0
    for pid in pids:
        if not pid:
            continue
        try:
            total += psutil.Process(pid).memory_info().rss
        except (psutil.Error, OSError):
            continue
    return round(total / 1024 ** 2, 1)


def estimate_tokens(text: str) -> int:
    return max(0, round(len(text or "") / 4))


# ---------------------------------------------------------------------------
# run metrics
# ---------------------------------------------------------------------------
class RunRecorder:
    """Collects one run's timeline, tool latencies, token usage and peak RAM, then saves it to ``run_metrics``."""

    def __init__(self, metrics: "Metrics", run_id: str, thread_id: str, source: str | None, model: str | None,
                 mode: str | None, llama_pid=None):
        self.metrics, self.run_id, self.thread_id = metrics, run_id, thread_id
        self.source, self.model, self.mode = source, model, mode
        self.t0 = time.perf_counter()
        self.started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.timeline: list[dict] = []
        self._tool_t: dict[str, float] = {}
        self.tool_ms = 0
        self.tool_calls = 0
        self.retries = 0
        self._failed_tools: set[str] = set()
        self._llama_pid = llama_pid or (lambda: None)
        self.peak_ram = 0.0
        self.streamed_chars = 0
        self.saved = False
        self.sample()

    def ms(self) -> int:
        return int((time.perf_counter() - self.t0) * 1000)

    def sample(self) -> None:
        try:
            self.peak_ram = max(self.peak_ram, rss_mb([os.getpid(), self._llama_pid()]))
        except Exception:
            pass

    def add(self, ev: str, **data: Any) -> None:
        if len(self.timeline) < TIMELINE_MAX:
            self.timeline.append({"t_ms": self.ms(), "event": ev, **{k: v for k, v in data.items() if v is not None}})

    def tool_started(self, call_id: str, tool: str, tier: int | None, summary: str | None = None) -> None:
        self.tool_calls += 1
        if tool in self._failed_tools:
            self.retries += 1  # the model tried the same tool again after it failed
        self._tool_t[call_id] = time.perf_counter()
        self.add("tool.call", call_id=call_id, tool=tool, tier=tier, summary=(summary or "")[:200])

    def tool_finished(self, call_id: str, tool: str, ok: bool, summary: str | None = None,
                      error_code: str | None = None) -> int | None:
        t = self._tool_t.pop(call_id, None)
        latency = int((time.perf_counter() - t) * 1000) if t is not None else None
        if latency is not None:
            self.tool_ms += latency
        if not ok:
            self._failed_tools.add(tool)
        self.sample()
        self.add("tool.result", call_id=call_id, tool=tool, ok=ok, latency_ms=latency, error_code=error_code,
                 summary=(summary or "")[:300])
        event("tool finished", level=logging.INFO if ok else logging.WARNING, run_id=self.run_id,
              thread_id=self.thread_id, tool=tool, latency_ms=latency, error_code=error_code, source=self.source)
        return latency

    def finish(self, status: str, *, prompt_tokens: int | None = None, completion_tokens: int | None = None,
               error_trace: str | None = None) -> dict:
        if self.saved:
            return {}
        self.saved = True
        self.sample()
        total = self.ms()
        llm_ms = max(0, total - self.tool_ms)
        estimated = completion_tokens is None
        if completion_tokens is None and self.streamed_chars:
            completion_tokens = estimate_tokens("x" * self.streamed_chars)
        tps = round(completion_tokens / (llm_ms / 1000), 1) if completion_tokens and llm_ms > 50 else None
        self.add("run.finished", status=status)
        row = {"run_id": self.run_id, "thread_id": self.thread_id, "source": self.source, "model": self.model,
               "mode": self.mode, "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
               "tokens_estimated": int(estimated and completion_tokens is not None), "tokens_per_sec": tps,
               "tool_calls_count": self.tool_calls, "retries_count": self.retries, "peak_ram_mb": self.peak_ram,
               "total_ms": total, "llm_ms": llm_ms, "status": status, "error_trace": (error_trace or None),
               "timeline_json": json.dumps(self.timeline, ensure_ascii=False, default=str),
               "started_at": self.started_at,
               "finished_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds")}
        self.metrics.save(row)
        event("run finished", level=logging.INFO if status != "error" else logging.ERROR, run_id=self.run_id,
              thread_id=self.thread_id, status=status, latency_ms=total, model=self.model, source=self.source,
              error_code=None if status != "error" else "RUN_FAILED")
        return row


class Metrics:
    def __init__(self, db: Database):
        self.db = db
        db.script(SCHEMA)
        self._lock = threading.Lock()

    def save(self, row: dict) -> None:
        cols = list(row)
        with self._lock:
            self.db.execute(f"INSERT OR REPLACE INTO run_metrics ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                            tuple(row[c] for c in cols))

    def recorder(self, run_id: str, thread_id: str, source: str | None, model: str | None, mode: str | None,
                 llama_pid=None) -> RunRecorder:
        return RunRecorder(self, run_id, thread_id, source, model, mode, llama_pid)

    def get(self, run_id: str) -> dict | None:
        return self.db.one("SELECT * FROM run_metrics WHERE run_id=?", (run_id,))

    def recent(self, limit: int = 20, thread_id: str | None = None) -> list[dict]:
        cols = ("run_id,thread_id,source,model,mode,prompt_tokens,completion_tokens,tokens_per_sec,tool_calls_count,"
                "retries_count,peak_ram_mb,total_ms,status,started_at")
        if thread_id:
            return self.db.query(f"SELECT {cols} FROM run_metrics WHERE thread_id=? ORDER BY started_at DESC LIMIT ?",
                                 (thread_id, limit))
        return self.db.query(f"SELECT {cols} FROM run_metrics ORDER BY started_at DESC LIMIT ?", (limit,))

    def detail(self, run_id: str, audit=None) -> dict:
        r = self.get(run_id)
        if not r:
            raise NotFound("Unknown run")
        d = dict(r)
        try:
            d["timeline"] = json.loads(d.pop("timeline_json") or "[]")
        except ValueError:
            d["timeline"] = []
        d["tools"] = [{"call_id": e.get("call_id"), "tool": e.get("tool"), "ok": e.get("ok"),
                       "latency_ms": e.get("latency_ms"), "error_code": e.get("error_code")}
                      for e in d["timeline"] if e.get("event") == "tool.result"]
        d["audit"] = audit.for_run(run_id) if audit is not None else []
        return d

    def engine_stats(self, llama=None) -> dict:
        """Compact live numbers for the Diagnostics header: tokens/s of recent runs, RAM, uptime."""
        recent = self.db.query("SELECT tokens_per_sec FROM run_metrics WHERE tokens_per_sec IS NOT NULL "
                               "ORDER BY started_at DESC LIMIT 5")
        tps = [r["tokens_per_sec"] for r in recent]
        llama_pid = llama.proc.pid if llama is not None and getattr(llama, "proc", None) else None
        vm = psutil.virtual_memory()
        return {
            "tokens_per_sec": round(sum(tps) / len(tps), 1) if tps else None,
            "backend_ram_mb": rss_mb([os.getpid()]),
            "engine_ram_mb": rss_mb([llama_pid]) if llama_pid else None,
            "system_ram_used_pct": vm.percent,
            "system_ram_gb": round(vm.total / 1024 ** 3, 1),
            "uptime_s": int(time.time() - STARTED_AT),
            "engine_state": getattr(llama, "state", None),
            "runs_total": self.db.one("SELECT count(*) AS n FROM run_metrics")["n"],
        }

    def prune(self, keep_days: int = 90) -> int:
        from datetime import timedelta

        cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat(timespec="milliseconds")
        return self.db.execute("DELETE FROM run_metrics WHERE started_at < ?", (cutoff,)).rowcount
