"""Shadow backup & 1-click undo (SPEC §8).

Usage inside a Tier 2/3 tool::

    op = ctx.begin_op()
    op.backup(path)            # before modifying an existing file
    ... modify ...
    op.created(new_path)       # for brand-new files
    op.commit("Added column Net to budget.xlsx")
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import shutil
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from send2trash import send2trash

from core.db import Database
from core.errors import NotFound, Conflict
from core.paths import IS_WINDOWS
from security.sandbox import HISTORY_DIRNAME, Sandbox

log = logging.getLogger(__name__)

HASH_LIMIT = 256 * 1024 * 1024
DIR_ZIP_LIMIT = 500 * 1024 * 1024
RETENTION_DAYS = 30
MAX_HISTORY_BYTES = 2 * 1024 * 1024 * 1024
TEXT_EXT = {".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm", ".log", ".ini", ".yaml", ".yml", ".py", ".js",
            ".ts", ".tsv", ".sql"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fingerprint(path: Path) -> str | None:
    try:
        if path.is_dir():
            return "dir"
        st = path.stat()
    except OSError:
        return None
    if st.st_size > HASH_LIMIT:
        return f"sz:{st.st_size}:{int(st.st_mtime)}"
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def unique_path(path: Path, tag: str | None = None) -> Path:
    """Non-clobbering sibling path: ``name (restored).ext`` when *tag* is given, else ``name (1).ext``."""
    if tag is None and not path.exists():
        return path
    stem, suffix = (path.name, "") if path.is_dir() else (path.stem, path.suffix)

    def make(i: int) -> Path:
        if tag:
            return path.with_name(f"{stem} ({tag}){suffix}" if i == 0 else f"{stem} ({tag} {i}){suffix}")
        return path.with_name(f"{stem} ({i}){suffix}")

    i = 0 if tag else 1
    cand = make(i)
    while cand.exists():
        i += 1
        cand = make(i)
    return cand


def _dir_size(p: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _hide(path: Path) -> None:
    if IS_WINDOWS:  # pragma: no cover - windows only
        try:
            import ctypes

            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)
        except Exception:
            pass


@dataclass
class _FileRec:
    workspace: str
    path: str
    action: str
    backup_path: str | None = None
    moved_to: str | None = None
    sha256_before: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class Operation:
    def __init__(self, svc: "BackupService", tool: str, tier: int, run_id: str | None, thread_id: str | None,
                 args: dict | None):
        self.svc = svc
        self.op_id = "op_" + uuid.uuid4().hex[:12]
        self.tool, self.tier, self.run_id, self.thread_id = tool, tier, run_id, thread_id
        self.args = args or {}
        self.files: list[_FileRec] = []
        self.committed = False

    # ---- recording -----------------------------------------------------
    def _history_dir(self, ws: Path) -> Path:
        root = self.svc.history_root
        if root is None:  # legacy layout (only when no app data folder is configured)
            d = ws / HISTORY_DIRNAME
            if not d.exists():
                d.mkdir(parents=True, exist_ok=True)
                _hide(d)
            return d
        d = root / self.svc.workspace_key(ws)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _backup_target(self, ws: Path, name: str) -> Path:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")[:-3]
        return self._history_dir(ws) / f"{ts}_{self.op_id[3:11]}_{name}"

    def backup(self, path: Path, action: str = "modified") -> str | None:
        """Copy an existing file (or zip a directory) into the history folder before it is changed
        (``%APPDATA%\\StarDesk\\history\\<workspace_id>``, SPEC §20.6)."""
        path = Path(path)
        ws = self.svc.sandbox.workspace_for(path)
        rec = _FileRec(str(ws), str(path), action)
        if path.is_file():
            target = self._backup_target(ws, path.name)
            shutil.copy2(path, target)
            rec.backup_path = str(target)
            rec.sha256_before = fingerprint(path)
        elif path.is_dir():
            if _dir_size(path) <= DIR_ZIP_LIMIT:
                target = self._backup_target(ws, path.name + ".zip")
                with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
                    for root, _dirs, files in os.walk(path):
                        for f in files:
                            fp = Path(root) / f
                            zf.write(fp, fp.relative_to(path))
                rec.backup_path = str(target)
                rec.extra["is_dir"] = True
        self.files.append(rec)
        return rec.backup_path

    def created(self, path: Path) -> None:
        path = Path(path)
        ws = self.svc.sandbox.workspace_for(path)
        self.files.append(_FileRec(str(ws), str(path), "created", extra={"is_dir": path.is_dir()}))

    def moved(self, src: Path, dst: Path) -> None:
        ws = self.svc.sandbox.workspace_for(Path(src))
        self.files.append(_FileRec(str(ws), str(src), "moved", moved_to=str(dst)))

    def deleted(self, path: Path) -> None:
        self.backup(Path(path), action="deleted")

    def external(self, action: str, ref: str, **extra: Any) -> None:
        """Non-file side effect (e.g. Outlook draft) with an undo handler registered for ``action``."""
        self.files.append(_FileRec("", ref, action, extra=extra))

    # ---- commit --------------------------------------------------------
    def commit(self, summary: str, ok: bool = True) -> str:
        if self.committed:
            return self.op_id
        self.committed = True
        db = self.svc.db
        db.execute(
            "INSERT INTO operations(op_id,run_id,thread_id,tool,tier,summary,args_json,created_at,status)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (self.op_id, self.run_id, self.thread_id, self.tool, self.tier, summary,
             json.dumps(self.args, default=str)[:20000], now_iso(), "ok" if ok else "failed"),
        )
        for r in self.files:
            after_path = Path(r.moved_to) if r.moved_to else Path(r.path)
            sha_after = mtime_after = None
            if r.action in ("modified", "overwritten", "created", "moved") and r.workspace:
                sha_after = fingerprint(after_path)
                try:
                    mtime_after = after_path.stat().st_mtime
                except OSError:
                    pass
            db.execute(
                "INSERT INTO op_files(op_id,workspace,path,action,backup_path,moved_to,sha256_before,sha256_after,"
                "mtime_after,extra_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (self.op_id, r.workspace, r.path, r.action, r.backup_path, r.moved_to, r.sha256_before, sha_after,
                 mtime_after, json.dumps(r.extra)),
            )
        return self.op_id


def default_workspace_key(ws: Path) -> str:
    return "ws_" + hashlib.sha1(os.path.normcase(str(ws)).encode("utf-8")).hexdigest()[:8]


class BackupService:
    def __init__(self, db: Database, sandbox: Sandbox, history_root: Path | None = None,
                 workspace_key: Callable[[Path], str] | None = None):
        """``history_root``: where backups go (SPEC §20.6). ``None`` keeps the v1.0 ``<ws>/.cowork_history``."""
        self.history_root = Path(history_root) if history_root else None
        self.workspace_key = workspace_key or default_workspace_key
        self.db = db
        self.sandbox = sandbox
        self.undo_handlers: dict[str, Callable[[dict], None]] = {}

    def begin(self, tool: str, tier: int, *, run_id: str | None = None, thread_id: str | None = None,
              args: dict | None = None) -> Operation:
        return Operation(self, tool, tier, run_id, thread_id, args)

    def register_undo_handler(self, action: str, fn: Callable[[dict], None]) -> None:
        self.undo_handlers[action] = fn

    # ---- queries -------------------------------------------------------
    def _files(self, op_id: str) -> list[dict]:
        rows = self.db.query("SELECT * FROM op_files WHERE op_id=? ORDER BY id", (op_id,))
        for r in rows:
            r["extra"] = json.loads(r.pop("extra_json") or "{}")
        return rows

    def _entry(self, op: dict) -> dict:
        files = self._files(op["op_id"])
        undoable = op["status"] == "ok" and not op["undone_at"] and any(
            f["action"] in ("modified", "overwritten", "created", "moved") or
            (f["action"] == "deleted" and f["backup_path"]) or f["action"] in self.undo_handlers
            for f in files)
        return {
            "op_id": op["op_id"], "run_id": op["run_id"], "thread_id": op["thread_id"], "tool": op["tool"],
            "tier": op["tier"], "created_at": op["created_at"], "summary": op["summary"],
            "files": [{"path": f["path"], "action": f["action"], "backup_path": f["backup_path"],
                       "moved_to": f["moved_to"]} for f in files],
            "undone": bool(op["undone_at"]), "undoable": undoable,
        }

    def history(self, workspace: str | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
        if workspace:
            ops = self.db.query(
                "SELECT * FROM operations WHERE op_id IN (SELECT op_id FROM op_files WHERE workspace=?)"
                " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?", (workspace, limit, offset))
        else:
            ops = self.db.query("SELECT * FROM operations ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                                (limit, offset))
        return [self._entry(o) for o in ops]

    def get(self, op_id: str) -> dict:
        op = self.db.one("SELECT * FROM operations WHERE op_id=?", (op_id,))
        if not op:
            raise NotFound(f"Operation {op_id} not found")
        return self._entry(op)

    # ---- undo ----------------------------------------------------------
    def undo(self, op_id: str) -> dict:
        op = self.db.one("SELECT * FROM operations WHERE op_id=?", (op_id,))
        if not op:
            raise NotFound(f"Operation {op_id} not found")
        if op["undone_at"]:
            raise Conflict("This action was already undone")
        restored: list[str] = []
        conflicts: list[str] = []
        for f in reversed(self._files(op_id)):
            try:
                self._undo_file(f, restored, conflicts)
            except Exception as e:  # keep going; report
                log.exception("undo failed for %s", f["path"])
                conflicts.append(f"{f['path']} ({e})")
        self.db.execute("UPDATE operations SET undone_at=?, status='undone' WHERE op_id=?", (now_iso(), op_id))
        return {"restored": restored, "conflicts": conflicts}

    def _undo_file(self, f: dict, restored: list[str], conflicts: list[str]) -> None:
        action, path = f["action"], Path(f["path"])
        if action in self.undo_handlers:
            self.undo_handlers[action](f)
            restored.append(f["path"])
            return
        if action in ("modified", "overwritten"):
            bp = Path(f["backup_path"]) if f["backup_path"] else None
            if not bp or not bp.exists():
                conflicts.append(f"{path} (backup missing)")
                return
            if path.exists() and fingerprint(path) != f["sha256_after"]:
                target = unique_path(path, "restored")
                shutil.copy2(bp, target)
                conflicts.append(f"{path} changed since — original restored as {target.name}")
                restored.append(str(target))
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bp, path)
            restored.append(str(path))
        elif action == "created":
            if not path.exists():
                return
            if path.is_dir():
                if any(path.iterdir()):
                    conflicts.append(f"{path} (folder not empty, left in place)")
                    return
                path.rmdir()
            else:
                if fingerprint(path) != f["sha256_after"]:
                    conflicts.append(f"{path} changed since it was created — left in place")
                    return
                send2trash(str(path))
            restored.append(str(path))
        elif action == "moved":
            dst = Path(f["moved_to"])
            if not dst.exists():
                conflicts.append(f"{dst} no longer exists")
                return
            target = path if not path.exists() else unique_path(path, "restored")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(target))
            if target != path:
                conflicts.append(f"{path} exists — moved back as {target.name}")
            restored.append(str(target))
        elif action == "deleted":
            bp = Path(f["backup_path"]) if f["backup_path"] else None
            if not bp or not bp.exists():
                conflicts.append(f"{path} (no backup — check the Recycle Bin)")
                return
            target = path if not path.exists() else unique_path(path, "restored")
            if f["extra"].get("is_dir"):
                target.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(bp) as zf:
                    zf.extractall(target)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(bp, target)
            restored.append(str(target))

    # ---- diff ----------------------------------------------------------
    def diff(self, op_id: str) -> dict:
        from tools.preview import build_preview  # local import to avoid cycles

        files = self._files(op_id)
        if not files:
            raise NotFound(f"Operation {op_id} not found")
        f = next((x for x in files if x["backup_path"] and x["action"] in ("modified", "overwritten")), files[0])
        path = Path(f["path"])
        bp = Path(f["backup_path"]) if f["backup_path"] else None
        ext = path.suffix.lower()
        if bp and bp.exists() and ext in TEXT_EXT and path.exists():
            def _read(p: Path) -> list[str]:
                return p.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[:5000]

            unified = "".join(difflib.unified_diff(_read(bp), _read(path), "before/" + path.name,
                                                   "after/" + path.name))
            return {"kind": "diff", "format": "unified", "path": str(path), "unified": unified or "(no changes)"}
        before = build_preview(bp) if bp and bp.exists() else None
        after_path = Path(f["moved_to"]) if f["moved_to"] else path
        after = build_preview(after_path) if after_path.exists() else None
        return {"kind": "diff", "format": "table" if ext in (".xlsx", ".csv") else "side_by_side",
                "path": str(path), "action": f["action"], "before": before, "after": after}

    # ---- retention -----------------------------------------------------
    def prune(self, days: int = RETENTION_DAYS, max_bytes: int = MAX_HISTORY_BYTES) -> int:
        removed = 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        old = self.db.query("SELECT op_id FROM operations WHERE created_at < ?", (cutoff,))
        for o in old:
            removed += self._drop_op(o["op_id"])
        # size cap per workspace
        for ws in {r["workspace"] for r in self.db.query("SELECT DISTINCT workspace FROM op_files") if r["workspace"]}:
            rows = self.db.query(
                "SELECT f.op_id, f.backup_path, o.created_at FROM op_files f JOIN operations o USING(op_id)"
                " WHERE f.workspace=? AND f.backup_path IS NOT NULL ORDER BY o.created_at", (ws,))
            sizes = [(r["op_id"], (os.path.getsize(r["backup_path"]) if os.path.exists(r["backup_path"]) else 0))
                     for r in rows]
            total = sum(s for _, s in sizes)
            for op_id, s in sizes:
                if total <= max_bytes:
                    break
                removed += self._drop_op(op_id)
                total -= s
        return removed

    def _drop_op(self, op_id: str) -> int:
        n = 0
        for f in self._files(op_id):
            if f["backup_path"] and os.path.exists(f["backup_path"]):
                try:
                    os.remove(f["backup_path"])
                    n += 1
                except OSError:
                    pass
        self.db.execute("DELETE FROM op_files WHERE op_id=?", (op_id,))
        self.db.execute("DELETE FROM operations WHERE op_id=?", (op_id,))
        return n
