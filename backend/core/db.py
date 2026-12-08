"""SQLite store for operations (backup/undo index) and chat threads (SPEC §8.2)."""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS operations (
  op_id TEXT PRIMARY KEY, run_id TEXT, thread_id TEXT, tool TEXT, tier INTEGER,
  summary TEXT, args_json TEXT, created_at TEXT, undone_at TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS op_files (
  id INTEGER PRIMARY KEY AUTOINCREMENT, op_id TEXT REFERENCES operations(op_id),
  workspace TEXT, path TEXT, action TEXT, backup_path TEXT, moved_to TEXT,
  sha256_before TEXT, sha256_after TEXT, mtime_after REAL, extra_json TEXT
);
CREATE INDEX IF NOT EXISTS ix_op_files_op ON op_files(op_id);
CREATE TABLE IF NOT EXISTS threads (
  thread_id TEXT PRIMARY KEY, title TEXT, created_at TEXT, updated_at TEXT
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | dict = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def close(self) -> None:
        with self._lock:
            self.conn.close()
