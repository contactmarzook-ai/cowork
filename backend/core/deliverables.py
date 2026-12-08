"""Deliverables panel (SPEC §31.2): every file a chat produced or changed, from the undo history and outputs."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.errors import NotFound

DOC_EXT = {".docx", ".txt", ".md"}  # PDFs use the history diff (reading them may need OCR)
KIND = {"created": "created", "modified": "changed", "overwritten": "changed", "moved": "moved", "deleted": "deleted",
        "outlook_draft_created": "email_draft", "outlook_moved": "email_moved", "office_live_snapshot": "office_edit"}


def thread_deliverables(db: Any, backup: Any, tid: str, path_key) -> list[dict]:
    """Newest state per file: what happened to it, whether it still exists, and what you can do with it."""
    ops = db.query("SELECT * FROM operations WHERE thread_id=? AND status IN ('ok','undone') ORDER BY created_at, rowid",
                   (tid,))
    refreshable = {r["path_key"] for r in db.query("SELECT path_key FROM outputs WHERE thread_id=?", (tid,))}
    items: dict[str, dict] = {}
    order: list[str] = []
    for op in ops:
        entry = backup._entry(op)
        rows = db.query("SELECT * FROM op_files WHERE op_id=? ORDER BY id", (op["op_id"],))
        for f in rows:
            action = f["action"]
            kind = KIND.get(action)
            if kind is None:
                continue
            extra = json.loads(f.get("extra_json") or "{}")
            path = f["moved_to"] or f["path"]
            external = kind in ("email_draft", "email_moved", "office_edit")
            key = f"{kind}:{path}" if external else path_key(path)
            prev = items.get(key)
            if kind == "changed" and prev and prev["kind"] == "created":
                kind = "created"  # made in this chat, then edited: still a new file
            if f["moved_to"]:
                items.pop(path_key(f["path"]), None)
            name = extra.get("subject") or ("Office edit" if kind == "office_edit" else Path(path).name)
            item = {"key": key, "path": None if external else path, "name": name, "kind": kind,
                    "from_path": f["path"] if f["moved_to"] else None, "op_id": op["op_id"],
                    "tool": op["tool"], "at": op["created_at"], "undone": bool(op["undone_at"]),
                    "undoable": bool(entry["undoable"]),
                    "comparable": bool(f["backup_path"]) and action in ("modified", "overwritten")
                    and Path(f["backup_path"]).exists()}
            if key not in items:
                order.append(key)
            items[key] = item
    for r in db.query("SELECT path, path_key FROM outputs WHERE thread_id=? ORDER BY created_at", (tid,)):
        if r["path_key"] not in items:
            order.append(r["path_key"])
            items[r["path_key"]] = {"key": r["path_key"], "path": r["path"], "name": Path(r["path"]).name,
                                    "kind": "created", "from_path": None, "op_id": None, "tool": None, "at": None,
                                    "undone": False, "undoable": False, "comparable": False}
    out = []
    for key in order:
        it = items.get(key)
        if not it:
            continue
        p = it["path"]
        it["exists"] = bool(p) and Path(p).exists()
        it["refreshable"] = bool(p) and path_key(p) in refreshable and it["exists"] and not it["undone"]
        out.append(it)
    return out


def compare(db: Any, backup: Any, op_id: str) -> dict:
    """Before/after of a changed file: the v1.8 clause diff for documents, else the undo-history diff."""
    files = db.query("SELECT * FROM op_files WHERE op_id=? AND action IN ('modified','overwritten') ORDER BY id",
                     (op_id,))
    if not files:
        raise NotFound("Nothing to compare for this change")
    f = files[0]
    path, bp = Path(f["path"]), Path(f["backup_path"] or "")
    if path.suffix.lower() in DOC_EXT and bp.is_file() and path.exists():
        from tools import diff_docs

        rows = diff_docs.diff_paras(diff_docs.read_paras(None, bp), diff_docs.read_paras(None, path))
        before = path.with_name(f"{path.stem} (before){path.suffix}")  # label, not the backup's internal name
        return diff_docs.preview(rows, str(before), str(path))
    return backup.diff(op_id)
