"""SQLite store for operations (backup/undo index) and chat threads (SPEC §8.2)."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from typing import Iterator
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
CREATE TABLE IF NOT EXISTS schedules (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, skill_id TEXT NOT NULL, workspace_id TEXT,
  inputs_json TEXT NOT NULL DEFAULT '{}', cron_or_preset TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  last_run_at TEXT, next_run_at TEXT, last_status TEXT, last_thread_id TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS pii_vault (
  thread_id TEXT NOT NULL, placeholder TEXT NOT NULL, category TEXT, value TEXT NOT NULL,
  PRIMARY KEY (thread_id, placeholder)
);
CREATE TABLE IF NOT EXISTS outputs (
  path_key TEXT PRIMARY KEY, path TEXT NOT NULL, thread_id TEXT, prompt TEXT, display TEXT, context_json TEXT,
  created_at TEXT
);
CREATE TABLE IF NOT EXISTS pii_exempt (
  thread_id TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (thread_id, value)
);
CREATE TABLE IF NOT EXISTS file_choices (
  thread_id TEXT NOT NULL, path_key TEXT NOT NULL, path TEXT NOT NULL, choice TEXT NOT NULL, copy_path TEXT,
  created_at TEXT, PRIMARY KEY (thread_id, path_key)
);
"""

# columns added after v1.0 (table, column, DDL) — applied with ALTER TABLE when missing
MIGRATIONS = [
    ("threads", "pinned", "INTEGER NOT NULL DEFAULT 0"),
    ("threads", "search_text", "TEXT"),
    ("threads", "source", "TEXT"),
    ("threads", "project_id", "TEXT"),  # v2.2 projects (SPEC §33.1)
]


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")  # safe with WAL; far fewer fsyncs on every write
        self.conn.executescript(SCHEMA)
        for table, col, ddl in MIGRATIONS:
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | dict = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run several statements atomically (the connection is in autocommit mode otherwise)."""
        with self._lock:
            self.conn.execute("BEGIN")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def script(self, sql: str) -> None:
        with self._lock:
            self.conn.executescript(sql)

    def close(self) -> None:
        with self._lock:
            self.conn.close()
