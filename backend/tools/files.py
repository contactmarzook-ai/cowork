"""File system & local OneDrive tools (SPEC §6.2)."""
from __future__ import annotations

import fnmatch
import os
import re
import shutil
import stat
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field
from send2trash import send2trash

from core.paths import IS_WINDOWS
from security.backup import unique_path
from core.errors import SandboxViolation
from security.sandbox import HISTORY_DIRNAME
from tools.base import ToolContext, ToolResult, tool
from tools.preview import build_preview, table_preview, text_preview

_CLOUD_ATTRS = 0x00400000 | 0x00001000 | 0x00040000  # RECALL_ON_DATA_ACCESS | OFFLINE | RECALL_ON_OPEN
TEXT_SEARCH_EXT = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".log", ".ini", ".yaml", ".yml"}
MAX_SEARCH_FILE_BYTES = 20 * 1024 * 1024


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def is_cloud_only(p: Path) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        return bool(os.stat(p).st_file_attributes & _CLOUD_ATTRS)  # type: ignore[attr-defined]
    except (OSError, AttributeError):
        return False


def is_hidden(p: Path) -> bool:
    if p.name.startswith(".") or p.name.lower() in ("desktop.ini", "thumbs.db") or p.name.startswith("~$"):
        return True
    if IS_WINDOWS:
        try:
            attrs = os.stat(p).st_file_attributes  # type: ignore[attr-defined]
            return bool(attrs & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM))
        except (OSError, AttributeError):
            return False
    return False


def entry(p: Path, root: Path) -> dict:
    try:
        st = p.stat()
        size, mtime = (st.st_size if p.is_file() else None), datetime.fromtimestamp(st.st_mtime).isoformat(
            timespec="seconds")
    except OSError:
        size, mtime = None, None
    try:
        rel = str(p.relative_to(root))
    except ValueError:
        rel = p.name
    d = {"name": p.name, "rel_path": rel, "path": str(p), "type": "dir" if p.is_dir() else "file", "size": size,
         "modified": mtime}
    if is_cloud_only(p):
        d["cloud_only"] = True
    return d


def walk(root: Path, recursive: bool):
    if not recursive:
        try:
            yield from sorted(root.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError:
            return
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != HISTORY_DIRNAME and not is_hidden(Path(dirpath) / d))
        for d in dirnames:
            yield Path(dirpath) / d
        for f in sorted(filenames):
            yield Path(dirpath) / f


def read_docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    import html

    return html.unescape(text)


def read_text_auto(path: Path, max_chars: int | None = None) -> str:
    raw = path.read_bytes() if max_chars is None else path.open("rb").read(max_chars * 4)
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return text[:max_chars] if max_chars else text


def _exists_tier(ctx: ToolContext, p: str, base_tier: int = 2, base_risk: str = "create") -> tuple[int, str]:
    target = ctx.path(p)
    return (3, "overwrite") if target.exists() else (base_tier, base_risk)


def _file_detail(p: Path) -> dict:
    d = {"path": str(p), "exists": p.exists()}
    if p.is_dir():
        n = sum(len(f) for _, _, f in os.walk(p))
        d.update(type="folder", files_inside=n)
    elif p.is_file():
        d.update(type="file", size_bytes=p.stat().st_size,
                 modified=datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="minutes"))
    return d


# ---------------------------------------------------------------------------
# Tier 1
# ---------------------------------------------------------------------------
class ListDirArgs(BaseModel):
    path: str = Field(".", description="Folder to list (absolute, or relative to the first workspace)")
    recursive: bool = Field(False, description="Include sub-folders")
    pattern: str = Field("*", description="Glob filter on file names, e.g. *.pdf")
    limit: int = Field(200, ge=1, le=1000)


@tool("list_dir", tier=1, risk="read", group="files",
      summarize=lambda a: f"List {Path(a.path).name or a.path}")
def list_dir(ctx: ToolContext, a: ListDirArgs) -> ToolResult:
    """List files and folders in a folder (name, size, modified date). Use this first to discover files."""
    root = ctx.path(a.path, must_exist=True)
    if root.is_file():
        return ToolResult(True, f"{root.name} is a file", data=[entry(root, root.parent)])
    items = []
    total = 0
    for p in walk(root, a.recursive):
        if is_hidden(p) or p.name == HISTORY_DIRNAME:
            continue
        if p.is_file() and not fnmatch.fnmatch(p.name.lower(), a.pattern.lower()):
            continue
        if p.is_dir() and a.pattern != "*" and not a.recursive:
            continue
        total += 1
        if len(items) < a.limit:
            items.append(entry(p, root))
    rows = [[i["rel_path"], i["type"], i["size"], i["modified"]] for i in items]
    more = f" (showing {len(items)} of {total})" if total > len(items) else ""
    return ToolResult(True, f"{total} item(s) in {root.name or root}{more}",
                      data={"folder": str(root), "items": [{k: v for k, v in i.items() if k != 'path'} for i in items],
                            "total": total},
                      preview=table_preview(["Name", "Type", "Size", "Modified"], rows, str(root)))


class SearchArgs(BaseModel):
    root: str = Field(".", description="Folder to search in")
    name_glob: Optional[str] = Field(None, description="File name pattern, e.g. *invoice*.pdf")
    content_query: Optional[str] = Field(None, description="Text that must appear inside the file (case-insensitive)")
    extensions: Optional[list[str]] = Field(None, description="Only these extensions, e.g. ['.xlsx','.pdf']")
    modified_after: Optional[str] = Field(None, description="YYYY-MM-DD")
    limit: int = Field(50, ge=1, le=500)


def _file_contains(p: Path, q: str) -> bool:
    ext = p.suffix.lower()
    try:
        if p.stat().st_size > MAX_SEARCH_FILE_BYTES or is_cloud_only(p):
            return False
        if ext in TEXT_SEARCH_EXT:
            return q in read_text_auto(p).lower()
        if ext == ".docx":
            return q in read_docx_text(p).lower()
        if ext == ".xlsx":
            from openpyxl import load_workbook

            wb = load_workbook(p, read_only=True, data_only=True)
            try:
                for ws in wb.worksheets:
                    for row in ws.iter_rows(max_row=5000, values_only=True):
                        for v in row:
                            if v is not None and q in str(v).lower():
                                return True
            finally:
                wb.close()
            return False
        if ext == ".pdf":
            import pymupdf

            with pymupdf.open(p) as doc:
                for i in range(min(doc.page_count, 50)):
                    if q in doc[i].get_text().lower():
                        return True
    except Exception:
        return False
    return False


@tool("search_files", tier=1, risk="read", group="files",
      summarize=lambda a: "Search " + (f"'{a.content_query}'" if a.content_query else (a.name_glob or "files")))
def search_files(ctx: ToolContext, a: SearchArgs) -> ToolResult:
    """Find files by name pattern, extension, date and/or text content (searches txt, csv, docx, xlsx cells and PDF text)."""
    root = ctx.path(a.root, must_exist=True)
    exts = {e.lower() if e.startswith(".") else "." + e.lower() for e in (a.extensions or [])}
    after = datetime.fromisoformat(a.modified_after).timestamp() if a.modified_after else None
    q = a.content_query.lower() if a.content_query else None
    found, scanned = [], 0
    for p in walk(root, True):
        if not p.is_file() or is_hidden(p):
            continue
        scanned += 1
        if scanned > 20000:
            break
        if a.name_glob and not fnmatch.fnmatch(p.name.lower(), a.name_glob.lower()):
            continue
        if exts and p.suffix.lower() not in exts:
            continue
        if after and p.stat().st_mtime < after:
            continue
        if q:
            ctx.check_cancel()
            if not _file_contains(p, q):
                continue
        found.append(entry(p, root))
        if len(found) >= a.limit:
            break
    rows = [[f["rel_path"], f["size"], f["modified"]] for f in found]
    return ToolResult(True, f"Found {len(found)} file(s)",
                      data=[{"path": f["path"], "size": f["size"], "modified": f["modified"]} for f in found],
                      preview=table_preview(["File", "Size", "Modified"], rows, str(root)))


class ReadTextArgs(BaseModel):
    path: str
    max_chars: int = Field(20000, ge=100, le=200000)


@tool("read_text_file", tier=1, risk="read", group="files", summarize=lambda a: f"Read {Path(a.path).name}")
def read_text_file(ctx: ToolContext, a: ReadTextArgs) -> ToolResult:
    """Read a text-like file (.txt, .csv, .md, .json, .docx, ...). For Excel use excel_inspect; for PDFs/images use pdf_extract_text."""
    p = ctx.path(a.path, must_exist=True)
    if p.is_dir():
        return ToolResult(False, f"{p.name} is a folder; use list_dir")
    if is_cloud_only(p):
        return ToolResult(False, f"{p.name} is stored only in OneDrive online; open it once while online to sync it.")
    ext = p.suffix.lower()
    if ext in (".xlsx", ".xlsm", ".xls"):
        return ToolResult(False, "This is an Excel file — use excel_inspect / excel_read_range instead.")
    if ext in (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        return ToolResult(False, "Use pdf_extract_text for PDFs and images.")
    text = read_docx_text(p) if ext == ".docx" else read_text_auto(p)
    trunc = len(text) > a.max_chars
    shown = text[:a.max_chars]
    return ToolResult(True, f"Read {p.name} ({len(text):,} chars{', truncated' if trunc else ''})",
                      data={"path": str(p), "text": shown, "truncated": trunc}, preview=text_preview(text, str(p)))


# ---------------------------------------------------------------------------
# Tier 2 / 3
# ---------------------------------------------------------------------------
class WriteTextArgs(BaseModel):
    path: str = Field(..., description="Target file path (e.g. summary.txt or notes.md)")
    content: str
    encoding: str = "utf-8"


def _describe_write(ctx: ToolContext, a: WriteTextArgs) -> dict:
    p = ctx.path(a.path)
    out = {"title": f"{'Overwrite' if p.exists() else 'Create'} {p.name}",
           "details": {"path": str(p), "new_size_chars": len(a.content)}}
    if p.exists() and p.is_file():
        import difflib

        old = read_text_auto(p, 200_000).splitlines(keepends=True)
        diff = "".join(difflib.unified_diff(old, a.content.splitlines(keepends=True), "current", "new"))
        out["preview"] = {"kind": "diff", "format": "unified", "path": str(p), "unified": diff[:50000]}
        out["details"]["current_size_bytes"] = p.stat().st_size
    else:
        out["preview"] = text_preview(a.content, str(p))
    return out


@tool("write_text_file", tier=2, risk="create", group="files", classify=lambda c, a: _exists_tier(c, a.path),
      describe=_describe_write, editable_fields=["content"], summarize=lambda a: f"Write {Path(a.path).name}")
def write_text_file(ctx: ToolContext, a: WriteTextArgs) -> ToolResult:
    """Create a text file (.txt/.md/.csv/.json). Overwriting an existing file requires user approval."""
    p = ctx.path(a.path, for_write=True)
    op = ctx.begin_op("write_text_file", 3 if p.exists() else 2, {"path": str(p)})
    existed = p.exists()
    if existed:
        op.backup(p, "overwritten")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(a.content, encoding=a.encoding, newline="")
    if not existed:
        op.created(p)
    verb = "Overwrote" if existed else "Created"
    op_id = op.commit(f"{verb} {p.name}")
    return ToolResult(True, f"{verb} {p.name}", data={"path": str(p)}, op_id=op_id, outputs=[str(p)],
                      preview=text_preview(a.content, str(p)))


class FolderArgs(BaseModel):
    path: str


@tool("create_folder", tier=2, risk="create", group="files", summarize=lambda a: f"Create folder {Path(a.path).name}")
def create_folder(ctx: ToolContext, a: FolderArgs) -> ToolResult:
    """Create a folder (and any missing parent folders)."""
    p = ctx.path(a.path, for_write=True)
    if p.exists():
        return ToolResult(True, f"Folder {p.name} already exists", data={"path": str(p)})
    # record the top-most folder we create so undo removes all of it
    top = p
    while not top.parent.exists():
        top = top.parent
    op = ctx.begin_op("create_folder", 2, {"path": str(p)})
    p.mkdir(parents=True)
    op.created(top)
    return ToolResult(True, f"Created folder {p.name}", data={"path": str(p)}, op_id=op.commit(f"Created folder {p.name}"))


class CopyMoveArgs(BaseModel):
    src: str = Field(..., description="Existing file or folder")
    dest: str = Field(..., description="Destination path. If it is an existing folder, the item is placed inside it.")


def _target(ctx: ToolContext, a: CopyMoveArgs) -> tuple[Path, Path]:
    src = ctx.path(a.src, must_exist=True)
    dest = ctx.path(a.dest, for_write=True)
    if dest.is_dir() and not (src.is_dir() and dest == src):
        dest = dest / src.name
        ctx.sandbox.resolve(dest)
    return src, dest


def _cm_classify(base_risk: str):
    def f(ctx: ToolContext, a: CopyMoveArgs) -> tuple[int, str]:
        _src, dest = _target(ctx, a)
        return (3, "overwrite") if dest.exists() else (2, base_risk)

    return f


def _cm_describe(verb: str):
    def f(ctx: ToolContext, a: CopyMoveArgs) -> dict:
        src, dest = _target(ctx, a)
        title = f"{verb} {src.name} → {dest.parent.name}/{dest.name}"
        if dest.exists():
            title = f"{verb} {src.name} and REPLACE existing {dest.name}"
        return {"title": title, "details": {"from": str(src), "to": str(dest), "replaces": _file_detail(dest)
                                            if dest.exists() else None}}

    return f


@tool("copy_path", tier=2, risk="create", group="files", classify=_cm_classify("create"),
      describe=_cm_describe("Copy"), summarize=lambda a: f"Copy {Path(a.src).name} → {a.dest}")
def copy_path(ctx: ToolContext, a: CopyMoveArgs) -> ToolResult:
    """Copy a file or folder. Replacing an existing destination requires approval."""
    src, dest = _target(ctx, a)
    op = ctx.begin_op("copy_path", 3 if dest.exists() else 2, a.model_dump())
    if dest.exists():
        op.backup(dest, "overwritten")
        if dest.is_dir():
            shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dest, ignore=shutil.ignore_patterns(HISTORY_DIRNAME))
    else:
        shutil.copy2(src, dest)
    if not any(f.action == "overwritten" for f in op.files):
        op.created(dest)
    return ToolResult(True, f"Copied {src.name} to {dest}", data={"path": str(dest)}, outputs=[str(dest)],
                      op_id=op.commit(f"Copied {src.name} → {dest.parent.name}"))


@tool("move_path", tier=2, risk="move", group="files", classify=_cm_classify("move"),
      describe=_cm_describe("Move"), summarize=lambda a: f"Move {Path(a.src).name} → {a.dest}")
def move_path(ctx: ToolContext, a: CopyMoveArgs) -> ToolResult:
    """Move (or rename) a file or folder. Replacing an existing destination requires approval."""
    src, dest = _target(ctx, a)
    if src in ctx.sandbox.roots():
        return ToolResult(False, "A workspace root folder cannot be moved")
    if ctx.sandbox.is_read_only(src):
        return ToolResult(False, "Pasted screenshots are read-only here: copy it into a workspace instead")
    op = ctx.begin_op("move_path", 3 if dest.exists() else 2, a.model_dump())
    if dest.exists():
        op.backup(dest, "overwritten")
        send2trash(str(dest))
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    op.moved(src, dest)
    return ToolResult(True, f"Moved {src.name} to {dest}", data={"path": str(dest)}, outputs=[str(dest)],
                      op_id=op.commit(f"Moved {src.name} → {dest.parent.name}/{dest.name}"))


class RenameArgs(BaseModel):
    path: str
    new_name: str = Field(..., description="New file/folder name only (no folders)")


@tool("rename_path", tier=2, risk="edit", group="files", summarize=lambda a: f"Rename {Path(a.path).name} → {a.new_name}")
def rename_path(ctx: ToolContext, a: RenameArgs) -> ToolResult:
    """Rename a file or folder in place."""
    if any(ch in a.new_name for ch in '\\/:*?"<>|'):
        return ToolResult(False, "new_name must be a plain file name without folders or special characters")
    src = ctx.path(a.path, must_exist=True)
    dest = ctx.path(str(src.parent / a.new_name), for_write=True)
    if dest.exists() and dest != src:
        return ToolResult(False, f"{a.new_name} already exists in that folder")
    op = ctx.begin_op("rename_path", 2, a.model_dump())
    src.rename(dest)
    op.moved(src, dest)
    return ToolResult(True, f"Renamed {src.name} to {dest.name}", data={"path": str(dest)}, outputs=[str(dest)],
                      op_id=op.commit(f"Renamed {src.name} → {dest.name}"))


EXT_GROUPS = {
    "PDFs": {".pdf"}, "Excel": {".xlsx", ".xls", ".xlsm", ".csv"}, "Word": {".docx", ".doc", ".rtf"},
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic"},
    "Presentations": {".pptx", ".ppt"}, "Text": {".txt", ".md"}, "Archives": {".zip", ".7z", ".rar"},
    "Emails": {".msg", ".eml"},
}


class OrganizeArgs(BaseModel):
    root: str = Field(".", description="Folder whose top-level files will be organized")
    rule: Literal["by_extension", "by_month", "by_pattern"] = "by_extension"
    pattern_map: Optional[dict[str, str]] = Field(None, description="For by_pattern: {'*invoice*': 'Invoices'}")
    dry_run: bool = Field(True, description="true = only show the plan. Call again with false to apply.")


def _organize_plan(ctx: ToolContext, a: OrganizeArgs) -> tuple[Path, list[tuple[Path, Path]]]:
    root = ctx.path(a.root, must_exist=True)
    if ctx.sandbox.is_read_only(root):
        raise SandboxViolation(a.root, "This folder is read-only")
    plan = []
    for p in sorted(root.iterdir()):
        if not p.is_file() or is_hidden(p):
            continue
        folder = None
        if a.rule == "by_extension":
            folder = next((g for g, exts in EXT_GROUPS.items() if p.suffix.lower() in exts), "Other")
        elif a.rule == "by_month":
            folder = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m")
        else:
            for pat, f in (a.pattern_map or {}).items():
                if fnmatch.fnmatch(p.name.lower(), pat.lower()):
                    folder = f
                    break
        if folder:
            plan.append((p, root / folder / p.name))
    return root, plan


@tool("organize_files", tier=2, risk="move", group="files",
      classify=lambda c, a: (1, "read") if a.dry_run else (2, "move"),
      summarize=lambda a: f"Organize {Path(a.root).name or 'folder'} {a.rule.replace('_', ' ')}" + (" (preview)" if a.dry_run else ""))
def organize_files(ctx: ToolContext, a: OrganizeArgs) -> ToolResult:
    """Sort the top-level files of a folder into sub-folders by type, by month, or by name pattern. Always call with dry_run=true first and show the plan."""
    root, plan = _organize_plan(ctx, a)
    rows = [[s.name, str(d.parent.relative_to(root))] for s, d in plan]
    prev = table_preview(["File", "→ Folder"], rows, str(root))
    if a.dry_run:
        return ToolResult(True, f"Plan: move {len(plan)} file(s) into {len({r[1] for r in rows})} folder(s) (not applied yet)",
                          data={"moves": [{"file": r[0], "folder": r[1]} for r in rows[:100]]}, preview=prev)
    op = ctx.begin_op("organize_files", 2, a.model_dump())
    moved = 0
    for src, dest in plan:
        ctx.check_cancel()
        if not dest.parent.exists():
            dest.parent.mkdir(parents=True)
            op.created(dest.parent)
        dest = unique_path(dest)
        shutil.move(str(src), str(dest))
        op.moved(src, dest)
        moved += 1
    return ToolResult(True, f"Moved {moved} file(s) into folders", preview=prev,
                      op_id=op.commit(f"Organized {moved} files in {root.name} ({a.rule})"))


class DeleteArgs(BaseModel):
    path: str


def _describe_delete(ctx: ToolContext, a: DeleteArgs) -> dict:
    p = ctx.path(a.path, must_exist=True)
    return {"title": f"Move {p.name} to the Recycle Bin", "details": _file_detail(p), "preview": build_preview(p)}


@tool("delete_path", tier=3, risk="delete", group="files", describe=_describe_delete,
      summarize=lambda a: f"Delete {Path(a.path).name}")
def delete_path(ctx: ToolContext, a: DeleteArgs) -> ToolResult:
    """Delete a file or folder by moving it to the Recycle Bin (a backup is also kept for Undo). Requires user approval."""
    p = ctx.path(a.path, must_exist=True)
    if p in ctx.sandbox.roots():
        return ToolResult(False, "A workspace root folder cannot be deleted")
    op = ctx.begin_op("delete_path", 3, {"path": str(p)})
    op.deleted(p)
    send2trash(str(p))
    return ToolResult(True, f"Moved {p.name} to the Recycle Bin", data={"path": str(p)},
                      op_id=op.commit(f"Deleted {p.name} (Recycle Bin)"))


# ---------------------------------------------------------------------------
# Archives (SPEC §15.4)
# ---------------------------------------------------------------------------
ZIP_MAX_MEMBERS = 10_000
ZIP_MAX_TOTAL = 2 * 1024 ** 3
ZIP_MAX_RATIO = 200
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class ZipSlipError(ValueError):
    pass


def _check_member_name(name: str) -> str:
    n = name.replace("\\", "/")
    if not n or n.startswith("/") or n.startswith("//") or _DRIVE_RE.match(n):
        raise ZipSlipError(f"absolute path in archive: {name!r}")
    parts = [x for x in n.split("/") if x not in ("", ".")]
    if any(x == ".." for x in parts):
        raise ZipSlipError(f"path traversal ('..') in archive: {name!r}")
    if any(":" in x for x in parts):  # NTFS alternate data streams / drive tricks
        raise ZipSlipError(f"invalid name in archive: {name!r}")
    return "/".join(parts)


def plan_zip_extract(ctx: ToolContext, zf: zipfile.ZipFile, dest: Path, members: list[str] | None = None
                     ) -> list[tuple[zipfile.ZipInfo, Path]]:
    """Validate every member before anything is written (zip-slip, symlinks, bombs). Raises ZipSlipError."""
    infos = zf.infolist()
    if len(infos) > ZIP_MAX_MEMBERS:
        raise ZipSlipError(f"archive has {len(infos)} entries (limit {ZIP_MAX_MEMBERS})")
    plan: list[tuple[zipfile.ZipInfo, Path]] = []
    total = 0
    dest_res = dest.resolve()
    for info in infos:
        rel = _check_member_name(info.filename)
        if not rel:
            continue
        if members and not any(fnmatch.fnmatch(rel, m) or fnmatch.fnmatch(Path(rel).name, m) for m in members):
            continue
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise ZipSlipError(f"symbolic link in archive: {info.filename!r}")
        if info.flag_bits & 0x1:
            raise ZipSlipError(f"encrypted entry (password protected): {info.filename!r}")
        total += info.file_size
        if total > ZIP_MAX_TOTAL:
            raise ZipSlipError("archive expands to more than 2 GB")
        if info.compress_size and info.file_size / max(info.compress_size, 1) > ZIP_MAX_RATIO and info.file_size > 10_000_000:
            raise ZipSlipError(f"suspicious compression ratio (zip bomb?): {info.filename!r}")
        target = ctx.sandbox.resolve(str(dest / rel), for_write=True)
        try:
            target.resolve().relative_to(dest_res)
        except ValueError:
            raise ZipSlipError(f"entry escapes the destination folder: {info.filename!r}") from None
        plan.append((info, target))
    return plan


class ZipExtractArgs(BaseModel):
    path: str = Field(..., description="The .zip file")
    dest_dir: Optional[str] = Field(None, description="Folder to extract into (default: new folder named after the zip)")
    members: Optional[list[str]] = Field(None, description="Only extract entries matching these globs, e.g. ['*.pdf']")


def _zip_dest(ctx: ToolContext, a: ZipExtractArgs) -> Path:
    src = ctx.path(a.path, must_exist=True)
    if a.dest_dir:
        return ctx.path(a.dest_dir, for_write=True)
    return unique_path(src.with_suffix(""))


def _zip_extract_tier(ctx: ToolContext, a: ZipExtractArgs) -> tuple[int, str]:
    if not a.dest_dir:
        return 2, "create"
    dest = ctx.path(a.dest_dir)
    if not dest.exists():
        return 2, "create"
    with zipfile.ZipFile(ctx.path(a.path, must_exist=True)) as zf:
        try:
            plan = plan_zip_extract(ctx, zf, dest, a.members)
        except ZipSlipError:
            return 2, "create"  # execution refuses it anyway
    return (3, "overwrite") if any(t.exists() and not i.is_dir() for i, t in plan) else (2, "create")


def _describe_zip_extract(ctx: ToolContext, a: ZipExtractArgs) -> dict:
    src = ctx.path(a.path, must_exist=True)
    dest = _zip_dest(ctx, a)
    with zipfile.ZipFile(src) as zf:
        plan = plan_zip_extract(ctx, zf, dest, a.members)
    over = [str(t) for i, t in plan if t.exists() and not i.is_dir()]
    return {"title": f"Extract {src.name} → {dest.name}",
            "details": {"destination": str(dest), "files": sum(1 for i, _ in plan if not i.is_dir()),
                        "will_overwrite": over[:50]}}


@tool("zip_extract", tier=2, risk="create", group="archive", classify=_zip_extract_tier, describe=_describe_zip_extract,
      summarize=lambda a: f"Extract {Path(a.path).name}")
def zip_extract(ctx: ToolContext, a: ZipExtractArgs) -> ToolResult:
    """Safely extract a .zip archive inside the workspace (default: into a new folder named after the zip).
    Entries that would escape the folder, symlinks and zip bombs are refused."""
    src = ctx.path(a.path, must_exist=True)
    if src.suffix.lower() != ".zip" and not zipfile.is_zipfile(src):
        return ToolResult(False, "Not a .zip archive")
    dest = _zip_dest(ctx, a)
    with zipfile.ZipFile(src) as zf:
        try:
            plan = plan_zip_extract(ctx, zf, dest, a.members)
        except ZipSlipError as e:
            return ToolResult(False, f"Refused to extract {src.name}: {e}. Nothing was extracted.")
        if not plan:
            return ToolResult(False, "No matching entries in the archive")
        op = ctx.begin_op("zip_extract", 2, {"path": str(src), "dest_dir": str(dest)})
        new_dirs: list[Path] = []

        def mkdirs(d: Path) -> None:
            missing = []
            while not d.exists():
                missing.append(d)
                d = d.parent
            for m in reversed(missing):
                m.mkdir()
                new_dirs.append(m)
                op.created(m)

        mkdirs(dest)
        written: list[str] = []
        for i, (info, target) in enumerate(plan):
            ctx.check_cancel()
            if info.is_dir():
                mkdirs(target)
                continue
            mkdirs(target.parent)
            existed = target.exists()
            if existed:
                op.backup(target, "overwritten")
            with zf.open(info) as srcf, open(target, "wb") as out:
                shutil.copyfileobj(srcf, out, 1024 * 1024)
            if not existed:
                op.created(target)
            written.append(str(target))
            if i % 50 == 0:
                ctx.progress(f"Extracted {i + 1}/{len(plan)}", (i + 1) / len(plan))
    op_id = op.commit(f"Extracted {len(written)} file(s) from {src.name}")
    rows = [[str(Path(w).relative_to(dest)), Path(w).stat().st_size] for w in written[:200]]
    return ToolResult(True, f"Extracted {len(written)} file(s) to {dest.name}",
                      data={"dest_dir": str(dest), "files": [r[0] for r in rows[:100]], "count": len(written)},
                      op_id=op_id, outputs=[str(dest)], preview=table_preview(["file", "bytes"], rows, str(dest)))


class ZipCreateArgs(BaseModel):
    paths: list[str] = Field(..., min_length=1, description="Files and/or folders to include")
    output_path: str = Field(..., description="Target .zip file")


@tool("zip_create", tier=2, risk="create", group="archive", classify=lambda c, a: _exists_tier(c, a.output_path),
      summarize=lambda a: f"Create {Path(a.output_path).name}")
def zip_create(ctx: ToolContext, a: ZipCreateArgs) -> ToolResult:
    """Bundle files and folders into a .zip archive (e.g. to email a set of documents)."""
    dest = ctx.path(a.output_path, for_write=True)
    if dest.suffix.lower() != ".zip":
        return ToolResult(False, "output_path must end with .zip")
    sources = [ctx.path(p, must_exist=True) for p in a.paths]
    entries: list[tuple[Path, str]] = []
    for s in sources:
        if s.is_dir():
            for root, dirs, files in os.walk(s):
                dirs[:] = [d for d in dirs if d != HISTORY_DIRNAME]
                for f in files:
                    fp = Path(root) / f
                    if fp.resolve() == dest.resolve():
                        continue
                    entries.append((fp, fp.relative_to(s.parent).as_posix()))
        else:
            entries.append((s, s.name))
    if not entries:
        return ToolResult(False, "Nothing to add (the folders are empty)")
    existed = dest.exists()
    op = ctx.begin_op("zip_create", 3 if existed else 2, {"paths": [str(s) for s in sources], "output_path": str(dest)})
    if existed:
        op.backup(dest, "overwritten")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    seen: set[str] = set()
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, (fp, arc) in enumerate(entries):
            ctx.check_cancel()
            if arc in seen:
                continue
            seen.add(arc)
            zf.write(fp, arc)
            if i % 50 == 0:
                ctx.progress(f"Added {i + 1}/{len(entries)}", (i + 1) / len(entries))
    tmp.replace(dest)
    if not existed:
        op.created(dest)
    op_id = op.commit(f"{'Overwrote' if existed else 'Created'} {dest.name} ({len(seen)} files)")
    return ToolResult(True, f"Created {dest.name} with {len(seen)} file(s) ({dest.stat().st_size:,} bytes)",
                      data={"path": str(dest), "files": len(seen)}, op_id=op_id, outputs=[str(dest)])


# ---------------------------------------------------------------------------
# OneDrive detection (used by onboarding)
# ---------------------------------------------------------------------------
def onedrive_locations() -> list[dict]:
    found: dict[str, dict] = {}
    for var, kind in (("OneDriveCommercial", "commercial"), ("OneDriveConsumer", "personal"), ("OneDrive", "personal")):
        v = os.environ.get(var)
        if v and Path(v).is_dir():
            found.setdefault(os.path.normcase(v), {"kind": kind, "path": v})
    if IS_WINDOWS:  # pragma: no cover - windows only
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\OneDrive\Accounts") as k:
                i = 0
                while True:
                    try:
                        sub = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(k, sub) as sk:
                            folder, _ = winreg.QueryValueEx(sk, "UserFolder")
                            if folder and Path(folder).is_dir():
                                kind = "personal" if sub.lower() == "personal" else "commercial"
                                found.setdefault(os.path.normcase(folder), {"kind": kind, "path": folder})
                    except OSError:
                        continue
        except OSError:
            pass
    return list(found.values())


# ---------------------------------------------------------------------------
# v1.6 offline semantic search over indexed workspaces (SPEC §21.2)
# ---------------------------------------------------------------------------
class SemanticSearchArgs(BaseModel):
    query: str = Field(..., min_length=2, description="What to look for, in plain words (meaning, not exact text)")
    top_k: int = Field(5, ge=1, le=20, description="How many passages to return")
    folder: Optional[str] = Field(None, description="Optional folder to search within (default: all indexed folders)")


@tool("semantic_search", tier=1, risk="read", group="rag", summarize=lambda a: f"Search documents for “{a.query}”")
def semantic_search(ctx: ToolContext, a: SemanticSearchArgs) -> ToolResult:
    """Find passages by meaning across the user's indexed folders (PDF, Word, PowerPoint, Excel, text).
    Returns file path, page/slide/sheet reference and a snippet for each hit — cite them in the answer."""
    from core.rag import get_index

    ix = get_index()
    if ix is None or not ix.enabled_ids():
        return ToolResult(False, "No folders are indexed for search yet. Ask the user to click “Index workspace” "
                                 "(hover a folder in the left pane, or Settings → Semantic search). "
                                 "Meanwhile use search_files / read the files directly.")
    under = str(ctx.path(a.folder, must_exist=True)) if a.folder else None

    def allowed(p: str) -> bool:
        try:
            ctx.sandbox.resolve(p)
            return True
        except Exception:
            return False

    hits = ix.search(a.query, a.top_k, allow=allowed, under=under)
    pending = [w for w, s in ix.status()["workspaces"].items() if s["enabled"] and s["state"] in ("queued", "indexing")]
    note = " (indexing is still running, so results may be incomplete)" if pending else ""
    if not hits:
        return ToolResult(True, f"No matching passages for “{a.query}”{note}", data={"results": []})
    return ToolResult(True, f"{len(hits)} passage(s) for “{a.query}”{note}",
                      data={"results": hits, "embedder": ix.embedder.name})
