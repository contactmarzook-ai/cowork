"""Batch folder processor: map one small LLM call over many files, reduce to one Excel/CSV table (SPEC §21.1).

Built so 3B–7B local models with an 8K context can handle 10–50+ files: every file gets its own short, structured
request instead of all files being pasted into one conversation.
"""
from __future__ import annotations

import csv
import fnmatch
import json
import os
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

from tools.base import ToolContext, ToolResult, execute_call, tool
from tools.preview import table_preview

DEFAULT_MAX_CHARS = 6000
READABLE = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".docx", ".dotx", ".xlsx", ".xlsm", ".xls",
            ".csv", ".tsv", ".pptx", ".txt", ".md", ".json", ".xml", ".html", ".htm", ".eml"}
SYSTEM = ("You extract structured data from ONE file for a table. Reply with ONE JSON object and nothing else — "
          "no prose, no code fences.\n"
          "Keys (exactly): {keys}\n"
          "Use the value as written in the file (numbers without currency symbols). If a value is not in the file, "
          "use an empty string. Never invent values.")
STRICT = "Your last reply was not valid JSON. Reply ONLY with the JSON object, e.g. {example}"


class BatchArgs(BaseModel):
    folder_path: str = Field(..., description="Folder with the files to process")
    glob_pattern: str = Field("*.pdf", description="Which files, e.g. '*.pdf', '*.docx', 'inv_*.pdf', '**/*.pdf' "
                                                   "(recursive); several separated by ';'")
    instruction: str = Field(..., min_length=3, description="What to extract or check in EACH file")
    output_schema: list[str] = Field(..., min_length=1, max_length=30,
                                     description="Column names for the output table, e.g. ['Invoice no', 'Date', "
                                                 "'Vendor', 'Total']")
    output_path: str = Field(..., description="Result table: .xlsx or .csv")
    max_files: int = Field(50, ge=1, le=200, description="Process at most this many files (name order)")

    @field_validator("output_schema")
    @classmethod
    def _cols(cls, v: list[str]) -> list[str]:
        out = []
        for c in v:
            c = str(c).strip()[:80]
            if c and c.lower() not in {x.lower() for x in out} and c.lower() not in ("file", "status / error"):
                out.append(c)
        if not out:
            raise ValueError("give at least one column name")
        return out


def _tier(ctx: ToolContext, a: BatchArgs) -> tuple[int, str]:
    return (3, "overwrite") if ctx.path(a.output_path).exists() else (2, "create")


def _describe(ctx: ToolContext, a: BatchArgs) -> dict:
    try:
        files, more = find_files(ctx, a)
        n = f"{len(files)} file(s)" + (f" (first {len(files)} of {len(files) + more})" if more else "")
    except Exception:
        n = "files"
    exists = ctx.path(a.output_path).exists()
    return {"title": f"Process {n} in {Path(a.folder_path).name} → {Path(a.output_path).name}",
            "details": {"folder": a.folder_path, "files": a.glob_pattern, "instruction": a.instruction,
                        "columns": ", ".join(a.output_schema), "output": a.output_path,
                        **({"note": "The existing output file will be replaced (a backup is kept for Undo)"}
                           if exists else {})}}


def find_files(ctx: ToolContext, a: BatchArgs) -> tuple[list[Path], int]:
    """Matching files in name order, capped at max_files; returns (files, how many more were skipped)."""
    folder = ctx.path(a.folder_path, must_exist=True)
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder")
    found: dict[str, Path] = {}
    for pat in [p.strip() for p in a.glob_pattern.split(";") if p.strip()] or ["*"]:
        recursive = pat.startswith("**/")
        name_pat = pat[3:] if recursive else pat
        it = folder.rglob("*") if recursive else folder.iterdir()
        for p in it:
            if not p.is_file() or p.name.startswith(("~$", ".")):
                continue
            if any(part.startswith(".") for part in p.relative_to(folder).parts[:-1]):
                continue  # hidden folders, .cowork_history
            if fnmatch.fnmatch(p.name.lower(), name_pat.lower()):
                found[os.path.normcase(str(p))] = p
    files = sorted(found.values(), key=lambda p: (str(p.parent).lower(), p.name.lower()))
    return files[: a.max_files], max(0, len(files) - a.max_files)


def read_file_text(ctx: ToolContext, p: Path, limit: int) -> str:
    """Text of one file through the existing reader tools (OCR included for scans and images)."""
    ext = p.suffix.lower()
    sub = ToolContext(sandbox=ctx.sandbox, backup=ctx.backup, settings=ctx.settings, run_id=ctx.run_id,
                      thread_id=ctx.thread_id, cancel=ctx.cancel)
    if ext in (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"):
        r = execute_call(sub, "pdf_extract_text", {"path": str(p)})
        text = (r.data or {}).get("text", "") if r.ok else ""
        text = re.sub(r"^--- Page (\d+) \((digital|ocr)\) ---$", r"[page \1]", text, flags=re.M)
    elif ext in (".docx", ".dotx"):
        r = execute_call(sub, "word_read", {"path": str(p)})
        lines = []
        for b in (r.data or {}).get("blocks", []) if r.ok else []:
            if b.get("type") == "table":
                lines += [" | ".join(map(str, b.get("columns", [])))] + [" | ".join(map(str, row))
                                                                       for row in b.get("rows", [])]
            elif b.get("items"):
                lines += [f"- {i}" for i in b["items"]]
            elif b.get("text"):
                lines.append(str(b["text"]))
        text = "\n".join(lines)
    elif ext in (".xlsx", ".xlsm", ".xls"):
        r = execute_call(sub, "excel_inspect", {"path": str(p)})
        text = json.dumps(r.data, ensure_ascii=False, default=str) if r.ok else ""
    elif ext == ".pptx":
        r = execute_call(sub, "ppt_read", {"path": str(p)})
        text = json.dumps(r.data, ensure_ascii=False, default=str) if r.ok else ""
    elif ext in READABLE:
        r = None
        text = p.read_text(encoding="utf-8", errors="replace")
    else:
        raise ValueError(f"{ext or 'this file type'} can't be read")
    if r is not None and not r.ok:
        raise ValueError(r.summary)
    text = text.strip()
    if not text:
        raise ValueError("no readable text")
    if len(text) > limit:
        text = text[:limit] + "\n…[rest of the file cut to fit]"
    return text


def _norm(k: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def parse_row(reply: str, columns: list[str]) -> dict[str, Any]:
    """Lenient JSON → {column: value}. Raises ValueError when there is no JSON object."""
    s = (reply or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.I | re.M)
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S)
    start = s.find("{")
    if start < 0:
        raise ValueError("the model did not return JSON")
    obj, end = None, len(s)
    while end > start:  # widest balanced object that parses
        end = s.rfind("}", start, end)
        if end < 0:
            break
        try:
            obj = json.loads(s[start:end + 1])
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(obj, dict):
        raise ValueError("the model did not return a JSON object")
    if len(obj) == 1 and isinstance(next(iter(obj.values())), dict):  # {"result": {...}}
        inner = next(iter(obj.values()))
        if any(_norm(k) in {_norm(c) for c in columns} for k in inner):
            obj = inner
    by_norm = {_norm(k): v for k, v in obj.items()}
    row = {}
    for c in columns:
        v = by_norm.get(_norm(c), "")
        if isinstance(v, (list, tuple)):
            v = ", ".join(str(x) for x in v)
        elif isinstance(v, dict):
            v = json.dumps(v, ensure_ascii=False)
        elif v is None:
            v = ""
        row[c] = v if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v).strip()
    return row


def _ask(llm, columns: list[str], instruction: str, name: str, text: str) -> dict[str, Any]:
    from langchain_core.messages import HumanMessage, SystemMessage

    keys = json.dumps(columns, ensure_ascii=False)
    msgs = [SystemMessage(content=SYSTEM.format(keys=keys)),
            HumanMessage(content=f"Task: {instruction}\nFile: {name}\n\n--- file content ---\n{text}")]
    reply = llm.invoke(msgs)
    content = reply.content if isinstance(reply.content, str) else str(reply.content)
    try:
        return parse_row(content, columns)
    except ValueError:
        example = json.dumps({c: "…" for c in columns}, ensure_ascii=False)
        again = llm.invoke(msgs + [reply, HumanMessage(content=STRICT.format(example=example))])
        return parse_row(again.content if isinstance(again.content, str) else str(again.content), columns)


def write_table(dest: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    header = ["File", *columns, "Status / Error"]
    tmp = dest.with_name(dest.name + ".tmp")
    if dest.suffix.lower() == ".csv":
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(header)
            for r in rows:
                w.writerow([r.get(h, "") for h in header])
    else:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        wb = Workbook()
        ws = wb.active
        ws.title = "Results"
        ws.append(header)
        for r in rows:
            ws.append([r.get(h, "") for h in header])
        bold, fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="4F46E5")
        for cell in ws[1]:
            cell.font, cell.fill = bold, fill
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        bad = PatternFill("solid", fgColor="FDE2E1")
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
            st = row[-1]
            if st.value and str(st.value) != "OK":
                st.fill, st.font = bad, Font(color="B91C1C")
        for i, h in enumerate(header, 1):
            longest = max([len(str(h))] + [len(str(r.get(h, ""))) for r in rows[:200]])
            ws.column_dimensions[get_column_letter(i)].width = max(10, min(60, longest + 2))
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        wb.save(tmp)
    os.replace(tmp, dest)


@tool("batch_process_folder", tier=2, risk="create", group="batch", classify=_tier, describe=_describe,
      summarize=lambda a: f"Batch-process {a.glob_pattern} in {Path(a.folder_path).name} → {Path(a.output_path).name}")
def batch_process_folder(ctx: ToolContext, a: BatchArgs) -> ToolResult:
    """Process MANY files (10–200) one by one: read each file, extract what `instruction` asks for into the columns of
    `output_schema`, and write one row per file (plus a Status / Error column) to an .xlsx or .csv table.
    Use this instead of reading files one at a time when there are more than a few files."""
    dest = ctx.path(a.output_path, for_write=True)
    if dest.suffix.lower() not in (".xlsx", ".csv"):
        return ToolResult(False, "output_path must end with .xlsx or .csv")
    llm_factory = ctx.extras.get("llm")
    if llm_factory is None:
        return ToolResult(False, "The batch processor needs the AI model, which is not available in this context")
    try:
        files, skipped = find_files(ctx, a)
    except ValueError as e:
        return ToolResult(False, str(e))
    files = [f for f in files if os.path.normcase(str(f)) != os.path.normcase(str(dest))]
    if not files:
        return ToolResult(False, f"No files match {a.glob_pattern} in {a.folder_path}")
    llm = llm_factory()
    limit = int(ctx.settings.get("batch.max_chars_per_file", DEFAULT_MAX_CHARS) or DEFAULT_MAX_CHARS)
    rows: list[dict[str, Any]] = []
    cancelled = False
    total = len(files)
    for i, p in enumerate(files):
        if ctx.cancel is not None and ctx.cancel.is_set():
            cancelled = True
            break
        ctx.progress(f"Processing file {i + 1}/{total}: {p.name}", i / total)
        row: dict[str, Any] = {"File": p.name}
        try:
            text = read_file_text(ctx, p, limit)
            if ctx.cancel is not None and ctx.cancel.is_set():
                cancelled = True
                break
            row.update(_ask(llm, a.output_schema, a.instruction, p.name, text))
            row["Status / Error"] = "OK"
        except InterruptedError:
            cancelled = True
            break
        except Exception as e:
            if ctx.cancel is not None and ctx.cancel.is_set():  # a reader stopped because of the cancel
                cancelled = True
                break
            msg = getattr(e, "message", None) or str(e) or e.__class__.__name__
            row.update({c: "" for c in a.output_schema})
            row["Status / Error"] = f"Error: {msg}"[:300]
        rows.append(row)
    done = len(rows)
    if cancelled:
        rows += [{"File": p.name, **{c: "" for c in a.output_schema}, "Status / Error": "Cancelled"}
                 for p in files[done:]]
    ctx.progress(f"Writing {dest.name}", 1.0)
    existed = dest.exists()
    op = ctx.begin_op("batch_process_folder", 3 if existed else 2,
                      {"folder_path": a.folder_path, "glob_pattern": a.glob_pattern, "output_path": str(dest)})
    if existed:
        op.backup(dest, "overwritten")
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_table(dest, a.output_schema, rows)
    if not existed:
        op.created(dest)
    ok_n = sum(1 for r in rows if r["Status / Error"] == "OK")
    err_n = sum(1 for r in rows if str(r["Status / Error"]).startswith("Error"))
    if cancelled:
        summary = f"Cancelled after {done} of {total} files — partial results saved to {dest.name}"
    else:
        summary = f"Processed {total} file(s) → {dest.name}: {ok_n} OK" + (f", {err_n} with errors" if err_n else "")
    if skipped:
        summary += f" ({skipped} more file(s) skipped by max_files)"
    header = ["File", *a.output_schema, "Status / Error"]
    preview = table_preview(header, [[r.get(h, "") for h in header] for r in rows], path=str(dest),
                            sheet="Results" if dest.suffix.lower() == ".xlsx" else None)
    errors = [f"{r['File']}: {r['Status / Error']}" for r in rows if str(r["Status / Error"]).startswith("Error")]
    return ToolResult(not cancelled, summary,
                      data={"path": str(dest), "files": total, "ok": ok_n, "errors": errors[:10],
                            "skipped": skipped, "cancelled": cancelled, "sample": rows[:5]},
                      op_id=op.commit(summary), outputs=[str(dest)], preview=preview)

