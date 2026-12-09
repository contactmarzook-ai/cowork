"""Local, append-only audit log of every tool call, approval decision and privacy-guard action (SPEC §24.1)."""
from __future__ import annotations

import csv
import io
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from core.db import Database
from core.errors import ValidationFailed

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, run_id TEXT, thread_id TEXT, source TEXT,
  llm_mode TEXT, model TEXT, tool TEXT, tier INTEGER, target_paths_json TEXT NOT NULL DEFAULT '[]',
  approval_status TEXT, ok INTEGER, error_code TEXT, duration_ms INTEGER, summary TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_created ON audit_log(created_at);
CREATE INDEX IF NOT EXISTS ix_audit_run ON audit_log(run_id);
CREATE TRIGGER IF NOT EXISTS audit_log_append_only BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""

SOURCES = ("chat", "quick_prompt", "skill", "schedule", "hot_folder", "mcp", "flow", "email_trigger", "team_report",
           "teams_chat")
APPROVALS = ("auto", "approved", "rejected", "edited")
COLUMNS = ("id", "created_at", "run_id", "thread_id", "source", "llm_mode", "model", "tool", "tier",
           "target_paths", "approval_status", "ok", "error_code", "duration_ms", "summary")
DEFAULT_RETENTION_DAYS = 90
MAX_LIMIT = 1000
MAX_EXPORT = 50_000

# argument names that carry a file or folder path
_PATH_HINTS = ("path", "folder", "file", "dest", "src", "source", "output", "target", "dir")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def target_paths(args: Any, limit: int = 20) -> list[str]:
    """File/folder paths named in a tool call's arguments (recursing into nested lists/dicts)."""
    out: list[str] = []

    def add(v: Any) -> None:
        if isinstance(v, str) and v.strip() and len(v) < 1024 and v not in out:
            out.append(v)
        elif isinstance(v, (list, tuple)):
            for x in v:
                add(x)

    def walk(d: Any) -> None:
        if isinstance(d, dict):
            for k, v in d.items():
                if any(h in str(k).lower() for h in _PATH_HINTS):
                    add(v)
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(d, list):
            for x in d:
                walk(x)

    walk(args)
    return out[:limit]


def error_code_for(summary: str | None) -> str:
    """Stable code for a failed tool result (tools report plain-language summaries)."""
    s = (summary or "").lower()
    if "file not found" in s or "folder not found" in s or "does not exist" in s:
        return "NOT_FOUND"  # the sandbox reports a missing file as "Blocked: File not found: …"
    for prefix, code in (("rejected", "REJECTED"), ("user rejected", "REJECTED"), ("blocked", "SANDBOX_VIOLATION"),
                         ("unknown tool", "UNKNOWN_TOOL"), ("permission denied", "PERMISSION_DENIED"),
                         ("file not found", "NOT_FOUND"), ("cancelled", "CANCELLED"), ("stopped", "CANCELLED"),
                         ("invalid", "INVALID_ARGS")):
        if s.startswith(prefix):
            return code
    if "is not available" in s:
        return "UNAVAILABLE"
    if "timed out" in s or "timeout" in s:
        return "TIMEOUT"
    return "TOOL_FAILED"


def _csv_cell(v: Any) -> Any:
    """Neutralise spreadsheet formulas in exported text (CSV injection)."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


class AuditLog:
    def __init__(self, db: Database, settings=None):
        self.db, self.settings = db, settings
        db.script(SCHEMA)

    # ---- writing -------------------------------------------------------
    def record(self, *, tool: str, run_id: str | None = None, thread_id: str | None = None,
               source: str | None = None, llm_mode: str | None = None, model: str | None = None,
               tier: int | None = None, paths: list[str] | None = None, approval_status: str = "auto",
               ok: bool | None = True, error_code: str | None = None, duration_ms: int | None = None,
               summary: str | None = None) -> int | None:
        """Append one row. Never raises: auditing must not break a run."""
        try:
            src = source if source in SOURCES else "chat"
            appr = approval_status if approval_status in APPROVALS else "auto"
            cur = self.db.execute(
                "INSERT INTO audit_log (created_at, run_id, thread_id, source, llm_mode, model, tool, tier,"
                " target_paths_json, approval_status, ok, error_code, duration_ms, summary)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (now_iso(), run_id, thread_id, src, llm_mode, model, (tool or "?")[:120], tier,
                 json.dumps((paths or [])[:20], ensure_ascii=False), appr,
                 None if ok is None else int(bool(ok)), error_code if not ok else None,
                 None if duration_ms is None else int(duration_ms), (summary or "")[:500]))
            return cur.lastrowid
        except Exception:
            log.exception("audit record failed")
            return None

    # ---- reading -------------------------------------------------------
    @staticmethod
    def _row(r: dict) -> dict:
        d = dict(r)
        try:
            d["target_paths"] = json.loads(d.pop("target_paths_json") or "[]")
        except ValueError:
            d["target_paths"] = []
        d["ok"] = None if d["ok"] is None else bool(d["ok"])
        return d

    def _where(self, f: dict[str, Any]) -> tuple[str, list]:
        sql, params = [], []
        if f.get("from"):
            sql.append("created_at >= ?")
            params.append(str(f["from"]))
        if f.get("to"):
            to = str(f["to"])
            sql.append("created_at <= ?")
            params.append(to + "T23:59:59.999" if len(to) == 10 else to)  # a bare date includes that whole day
        if f.get("source"):
            sql.append("source = ?")
            params.append(f["source"])
        if f.get("tool"):
            sql.append("tool = ?")
            params.append(f["tool"])
        if f.get("tier") not in (None, ""):
            sql.append("tier = ?")
            params.append(int(f["tier"]))
        if f.get("ok") not in (None, ""):
            okv = f["ok"]
            okb = okv if isinstance(okv, bool) else str(okv).lower() in ("1", "true", "yes")
            sql.append("ok = ?")
            params.append(int(okb))
        if f.get("approval_status"):
            sql.append("approval_status = ?")
            params.append(f["approval_status"])
        if f.get("run_id"):
            sql.append("run_id = ?")
            params.append(f["run_id"])
        if f.get("q"):
            like = "%" + str(f["q"]).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            sql.append("(summary LIKE ? ESCAPE '\\' OR tool LIKE ? ESCAPE '\\' OR target_paths_json LIKE ? ESCAPE '\\'"
                       " OR error_code LIKE ? ESCAPE '\\')")
            params += [like, like, like, like]
        return (" WHERE " + " AND ".join(sql)) if sql else "", params

    def query(self, limit: int = 100, offset: int = 0, **filters: Any) -> dict:
        limit = max(1, min(int(limit or 100), MAX_LIMIT))
        offset = max(0, int(offset or 0))
        where, params = self._where(filters)
        total = self.db.one(f"SELECT count(*) AS n FROM audit_log{where}", tuple(params))["n"]
        rows = self.db.query(f"SELECT * FROM audit_log{where} ORDER BY id DESC LIMIT ? OFFSET ?",
                             (*params, limit, offset))
        return {"items": [self._row(r) for r in rows], "total": total, "limit": limit, "offset": offset}

    def for_run(self, run_id: str) -> list[dict]:
        return [self._row(r) for r in self.db.query("SELECT * FROM audit_log WHERE run_id=? ORDER BY id", (run_id,))]

    def failed(self, limit: int = 20) -> list[dict]:
        return [self._row(r) for r in
                self.db.query("SELECT * FROM audit_log WHERE ok=0 ORDER BY id DESC LIMIT ?", (limit,))]

    def tools(self) -> list[str]:
        return [r["tool"] for r in self.db.query("SELECT DISTINCT tool FROM audit_log ORDER BY tool")]

    def export(self, fmt: str = "csv", **filters: Any) -> tuple[bytes, str, str]:
        """(content, media type, file name)."""
        if fmt not in ("csv", "json"):
            raise ValidationFailed("format must be 'csv' or 'json'")
        where, params = self._where(filters)
        rows = [self._row(r) for r in self.db.query(f"SELECT * FROM audit_log{where} ORDER BY id LIMIT ?",
                                                    (*params, MAX_EXPORT))]
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        if fmt == "json":
            return (json.dumps(rows, indent=1, ensure_ascii=False).encode("utf-8"), "application/json",
                    f"stardesk-audit-{stamp}.json")
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(COLUMNS)
        for r in rows:
            vals = {**r, "target_paths": "; ".join(r["target_paths"]),
                    "ok": "" if r["ok"] is None else ("yes" if r["ok"] else "no")}
            w.writerow([_csv_cell(vals.get(c)) for c in COLUMNS])
        # BOM so Excel opens UTF-8 (₹, names) correctly
        return ("﻿" + buf.getvalue()).encode("utf-8"), "text/csv", f"stardesk-audit-{stamp}.csv"

    # ---- retention -----------------------------------------------------
    def retention_days(self) -> int:
        v = self.settings.get("audit.retention_days", DEFAULT_RETENTION_DAYS) if self.settings else None
        try:
            return max(1, int(v or DEFAULT_RETENTION_DAYS))
        except (TypeError, ValueError):
            return DEFAULT_RETENTION_DAYS

    def prune(self, days: int | None = None) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days or self.retention_days())).isoformat(
            timespec="milliseconds")
        return self.db.execute("DELETE FROM audit_log WHERE created_at < ?", (cutoff,)).rowcount
