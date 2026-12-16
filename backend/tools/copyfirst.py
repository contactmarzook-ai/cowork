"""Copy-first file safety (SPEC §41.3).

Before a tool changes an Excel, Word or PDF file that already exists, the user picks:

* **Work on a copy** (default): ``<name>_StarDesk_Copy.<ext>`` is made next to the original and every edit goes
  to the copy. The result card says "Completed on copy — your original file is untouched."
* **Modify original**: the file is edited in place (still backed up and undoable, as before).

The choice is remembered per chat and per file, so a five-step Excel cleanup asks once, and later steps that name
the original are sent to the same copy. Files Star Desk created in the same chat, and copies it made, are its own
work and are edited without asking. Unattended runs (Teams, schedules, watched folders) always work on a copy.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from tools.base import ToolContext

OFFICE_EXT = {".xlsx", ".xlsm", ".docx", ".pdf"}
COPY_TAG = "_StarDesk_Copy"
DONE_BANNER = "Completed on copy — your original file is untouched."
# tools that change the file named by `path` itself (everything else writes to `output_path`)
IN_PLACE_KEY = {"excel_update_cells": "path", "excel_add_chart": "path", "excel_pivot": "path",
                "excel_write_table": "path"}


def path_key(p: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


@dataclass
class Memory:
    """What this chat already decided: path_key -> (choice, copy path), and files it made itself."""
    choices: dict[str, tuple[str, str | None]]
    own: set[str]

    @classmethod
    def empty(cls) -> "Memory":
        return cls({}, set())


def copy_name(original: Path) -> Path:
    """`Budget.xlsx` -> `Budget_StarDesk_Copy.xlsx`; an older copy from another chat is never reused."""
    first = original.with_name(f"{original.stem}{COPY_TAG}{original.suffix}")
    if not first.exists():
        return first
    i = 2
    while True:
        cand = original.with_name(f"{original.stem}{COPY_TAG}_{i}{original.suffix}")
        if not cand.exists():
            return cand
        i += 1


def target(ctx: ToolContext, name: str, args: dict, risk: str) -> tuple[str, Path] | None:
    """The existing Office file this call would change, as (argument name, path), or None."""
    if risk == "read" or not isinstance(args, dict):
        return None
    key = IN_PLACE_KEY.get(name)
    if key is None and args.get("output_path"):
        key = "output_path"
    raw = args.get(key) if key else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        p = ctx.path(raw)
    except Exception:
        return None
    if p.suffix.lower() not in OFFICE_EXT or not p.is_file():
        return None
    return key, p


def annotate(ctx: ToolContext, pending: list[dict], memory: Memory, unattended: bool) -> list[dict]:
    """Add copy-first decisions to classified calls (graph `agent` node).

    * remembered "copy" (or an unattended run): the call is pointed at the copy (``on_copy``);
    * remembered "original", own files and copies: unchanged;
    * otherwise ``file_choice`` is set, which sends the call to the approval card.
    """
    out = []
    copies_made: dict[str, str] = {}  # same original twice in one turn -> one copy
    for p in pending:
        p = dict(p)
        hit = None if p.get("error") else target(ctx, p["name"], p.get("args") or {}, p.get("risk", ""))
        if hit:
            key, path = hit
            k = path_key(path)
            known = memory.choices.get(k)
            if k in memory.own or COPY_TAG in path.stem:
                pass
            elif known and known[0] == "original":
                pass
            elif known and known[0] == "copy" and known[1]:
                p["args"] = {**p["args"], key: known[1]}
                p["on_copy"] = {"key": key, "original": str(path), "copy": known[1]}
            else:
                copy = copies_made.get(k) or str(copy_name(path))
                copies_made[k] = copy
                info = {"key": key, "original": str(path), "copy": copy}
                if unattended:
                    p["args"] = {**p["args"], key: copy}
                    p["on_copy"] = info
                else:
                    p["file_choice"] = info
        out.append(p)
    return out


def apply_choice(p: dict, choice: str) -> dict:
    """Resolve a pending ``file_choice`` with the user's pick ("copy" is the default)."""
    fc = p.get("file_choice")
    if not fc:
        return p
    p = {k: v for k, v in p.items() if k != "file_choice"}
    if choice == "original":
        p["kept_original"] = fc
        return p
    p["args"] = {**(p.get("args") or {}), fc["key"]: fc["copy"]}
    p["on_copy"] = fc
    return p


def ensure_copy(ctx: ToolContext, info: dict) -> None:
    """Make the copy before the tool runs (undoable: Undo removes it)."""
    src, dst = Path(info["original"]), Path(info["copy"])
    if dst.exists() or not src.is_file():
        return
    op = ctx.begin_op("work_on_copy", 2, {"original": str(src), "copy": str(dst)})
    shutil.copy2(src, dst)
    op.created(dst)
    op.commit(f"Made a working copy {dst.name}")
