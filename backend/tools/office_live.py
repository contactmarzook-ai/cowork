"""Live Office Companion: edit the workbook / slide / document / email that is OPEN right now (SPEC §18).

All COM work runs on ONE dedicated STA thread. We attach with GetActiveObject only — an Office app is
never launched, saved or closed by these tools (except office_live_save, Tier 3).
"""
from __future__ import annotations

import concurrent.futures as cf
import html
import logging
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal, Optional, Union

from pydantic import BaseModel, Field

from core.errors import CoworkError
from core.paths import IS_WINDOWS, data_dir
from security.backup import unique_path
from tools.base import ToolContext, ToolResult, tool
from tools.preview import table_preview, text_preview

log = logging.getLogger(__name__)

PROGIDS = {"excel": "Excel.Application", "powerpoint": "PowerPoint.Application", "word": "Word.Application",
           "outlook": "Outlook.Application"}
APP_LABEL = {"excel": "Excel", "powerpoint": "PowerPoint", "word": "Word", "outlook": "Outlook"}
FOREGROUND_EXE = {"excel.exe": "excel", "powerpnt.exe": "powerpoint", "winword.exe": "word", "outlook.exe": "outlook"}
SNAPSHOT_DIR = "live_snapshots"
SNAPSHOT_DAYS = 30
CALL_TIMEOUT = 30
CTRL_Z = {"excel": "Excel clears its own undo list when another program edits a workbook, so Ctrl+Z won't revert "
                   "this — use Undo in Star Desk (restores the snapshot as a copy).",
          "powerpoint": "You can press Ctrl+Z in PowerPoint to revert, or use Undo in Star Desk (restores a copy).",
          "word": "You can press Ctrl+Z in Word to revert this edit.",
          "outlook": "You can press Ctrl+Z in the email window to revert this edit."}


class OfficeNotOpen(CoworkError):
    status = 409
    code = "OFFICE_NOT_OPEN"


# ---------------------------------------------------------------------------
# bridge
# ---------------------------------------------------------------------------
class OfficeBridge:
    """Owns the STA thread. ``get_active(progid)`` is injectable for tests/demos (fake object models)."""

    def __init__(self, get_active: Callable[[str], Any] | None = None,
                 foreground: Callable[[], str | None] | None = None):
        self._get_active = get_active
        self._foreground = foreground
        self._executor: cf.ThreadPoolExecutor | None = None

    def _init_thread(self) -> None:
        if IS_WINDOWS and self._get_active is None:  # pragma: no cover - windows only
            import pythoncom  # type: ignore

            pythoncom.CoInitialize()

    def _exec(self) -> cf.ThreadPoolExecutor:
        if self._executor is None:
            self._executor = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="office-sta",
                                                   initializer=self._init_thread)
        return self._executor

    def supported(self) -> bool:
        if self._get_active is not None:
            return True
        if not IS_WINDOWS:
            return False
        try:  # pragma: no cover - windows only
            import win32com.client  # type: ignore  # noqa: F401

            return True
        except ImportError:  # pragma: no cover
            return False

    def active(self, app: str) -> Any:
        """The running Office app (on the STA thread). Raises OfficeNotOpen."""
        progid = PROGIDS[app]
        try:
            if self._get_active is not None:
                obj = self._get_active(progid)
            else:  # pragma: no cover - windows only
                import win32com.client  # type: ignore

                obj = win32com.client.GetActiveObject(progid)
        except Exception:
            obj = None
        if obj is None:
            raise OfficeNotOpen(f"{APP_LABEL[app]} isn't open. Open the file in {APP_LABEL[app]} and try again.")
        return obj

    def running(self, app: str) -> Any | None:
        try:
            return self.active(app)
        except OfficeNotOpen:
            return None

    def call(self, fn: Callable[[], Any], timeout: float = CALL_TIMEOUT) -> Any:
        if not self.supported():
            raise OfficeNotOpen("Live Office editing needs Windows with Microsoft Office (pywin32).")
        try:
            return self._exec().submit(fn).result(timeout=timeout)
        except cf.TimeoutError as e:
            raise OfficeNotOpen("Office did not respond. Is a dialog box or a cell being edited? "
                                "Press Esc in Office and try again.") from e

    def foreground_app(self) -> str | None:
        if self._foreground is not None:
            return self._foreground()
        if not IS_WINDOWS:
            return None
        try:  # pragma: no cover - windows only
            import psutil
            import win32gui  # type: ignore
            import win32process  # type: ignore

            _, pid = win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())
            return FOREGROUND_EXE.get(psutil.Process(pid).name().lower())
        except Exception:
            return None


BRIDGE = OfficeBridge()


def set_bridge(b: OfficeBridge) -> None:
    global BRIDGE
    BRIDGE = b


def _available() -> bool:
    return BRIDGE.supported()


def _s(v: Any) -> str:
    try:
        return "" if v is None else str(v)
    except Exception:
        return ""


def _g(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception:
        return default


# ---------------------------------------------------------------------------
# A1 helpers
# ---------------------------------------------------------------------------
_CELL_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?(\d+)$")


def col_num(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def col_letters(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_range(addr: str) -> tuple[int, int, int, int]:
    """'B2:D5' → (row1, col1, row2, col2). Single cell allowed."""
    parts = addr.replace("$", "").split("!")[-1].split(":")
    m1 = _CELL_RE.match(parts[0].strip())
    m2 = _CELL_RE.match(parts[-1].strip())
    if not m1 or not m2:
        raise ValueError(f"'{addr}' is not a cell range like A1 or B2:D10")
    r1, c1, r2, c2 = int(m1.group(2)), col_num(m1.group(1)), int(m2.group(2)), col_num(m2.group(1))
    return min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2)


def a1(r1: int, c1: int, r2: int | None = None, c2: int | None = None) -> str:
    s = f"{col_letters(c1)}{r1}"
    if r2 is not None and (r2 != r1 or c2 != c1):
        s += f":{col_letters(c2)}{r2}"  # type: ignore[arg-type]
    return s


def _grid(v: Any) -> list[list[Any]]:
    if isinstance(v, (tuple, list)):
        return [list(r) if isinstance(r, (tuple, list)) else [r] for r in v]
    return [[v]]


def _cell(v: Any) -> Any:
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return int(v)
    if hasattr(v, "year") and hasattr(v, "month"):
        try:
            return v.strftime("%Y-%m-%d")
        except Exception:
            return str(v)
    return v


_COLORS = {"yellow": "FFF2CC", "green": "E2F0D9", "red": "F8CBAD", "orange": "FCE4D6", "blue": "DDEBF7",
           "grey": "EDEDED", "gray": "EDEDED", "white": "FFFFFF", "black": "000000", "darkred": "C00000",
           "darkgreen": "548235", "darkblue": "1F4E79"}


def bgr(color: str) -> int:
    """'#RRGGBB' or a name → Office BGR integer."""
    c = _COLORS.get(color.strip().lower(), color.strip().lstrip("#"))
    if not re.fullmatch(r"[0-9a-fA-F]{6}", c):
        raise ValueError(f"unknown colour '{color}' (use a name like yellow or #RRGGBB)")
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    return r | (g << 8) | (b << 16)


# ---------------------------------------------------------------------------
# snapshots & undo
# ---------------------------------------------------------------------------
def snapshot_dir() -> Path:
    d = data_dir() / SNAPSHOT_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def prune_snapshots(days: int = SNAPSHOT_DAYS) -> int:
    cutoff = time.time() - days * 86400
    n = 0
    for p in snapshot_dir().glob("*"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
                n += 1
        except OSError:
            continue
    return n


def _snapshot_name(name: str, default_ext: str) -> Path:
    stem, ext = Path(name).stem or "untitled", Path(name).suffix or default_ext
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return unique_path(snapshot_dir() / f"{stamp} {stem}{ext}")


def take_snapshot(app: str, doc: Any) -> tuple[str | None, str]:
    """Copy of the document before an edit. Returns (snapshot path or None, original full name)."""
    full = _s(_g(doc, "FullName"))
    name = _s(_g(doc, "Name")) or "document"
    try:
        if app in ("excel", "powerpoint"):
            target = _snapshot_name(name, ".xlsx" if app == "excel" else ".pptx")
            doc.SaveCopyAs(str(target))  # current in-memory state; the open file is untouched
            return (str(target) if target.exists() else None), full
        if app == "word" and _s(_g(doc, "Path")) and Path(full).exists():
            target = _snapshot_name(name, ".docx")
            shutil.copy2(full, target)  # last saved version (Word has no SaveCopyAs)
            return str(target), full
    except Exception as e:
        log.warning("snapshot of %s failed: %s", name, e)
    return None, full


def undo_snapshot(row: dict) -> None:
    """Undo = restore the snapshot as a NEW file next to the original (never touches the open document)."""
    snap = Path(row["path"])
    if not snap.exists():
        raise FileNotFoundError(f"snapshot {snap.name} no longer exists")
    original = (row.get("extra") or {}).get("original") or ""
    folder = Path(original).parent if original and Path(original).parent.exists() and Path(original).is_absolute() \
        else snap.parent
    stem = Path(original).stem if original else snap.stem
    target = unique_path(folder / f"{stem} (before Star Desk){snap.suffix}")
    shutil.copy2(snap, target)


def _record(ctx: ToolContext, tool_name: str, tier: int, app: str, args: dict,
            summary: str, snapshot: tuple[str | None, str]) -> str:
    op = ctx.begin_op(tool_name, tier, args)
    snap, original = snapshot
    if snap:
        op.external("office_live_snapshot", snap, original=original, app=app)
    return op.commit(summary + ("" if snap else " (no snapshot — Office's own Ctrl+Z only)"))


# ---------------------------------------------------------------------------
# active context
# ---------------------------------------------------------------------------
def _excel_ctx(xl: Any) -> dict | None:
    wb = _g(xl, "ActiveWorkbook")
    if wb is None:
        return {"open": True, "title": None, "detail": "no workbook open"}
    ws = _g(xl, "ActiveSheet")
    sel = _g(xl, "Selection")
    return {"open": True, "title": _s(_g(wb, "Name")), "path": _s(_g(wb, "FullName")),
            "saved": bool(_g(wb, "Saved", True)), "sheet": _s(_g(ws, "Name")),
            "selection": _s(_g(sel, "Address")).replace("$", "") if sel is not None else None,
            "detail": _s(_g(ws, "Name"))}


def _ppt_ctx(pp: Any) -> dict | None:
    pres = _active_presentation(pp)
    if pres is None:
        return {"open": True, "title": None, "detail": "no presentation open"}
    idx = _active_slide_index(pp, pres)
    count = _g(_g(pres, "Slides"), "Count", 0)
    return {"open": True, "title": _s(_g(pres, "Name")), "path": _s(_g(pres, "FullName")), "slide": idx,
            "slides": count, "detail": f"Slide {idx}"}


def _word_ctx(wd: Any) -> dict | None:
    doc = _g(wd, "ActiveDocument")
    if doc is None:
        return {"open": True, "title": None, "detail": "no document open"}
    sel = _g(wd, "Selection")
    text = _s(_g(sel, "Text")).strip()
    return {"open": True, "title": _s(_g(doc, "Name")), "path": _s(_g(doc, "FullName")),
            "saved": bool(_g(doc, "Saved", True)), "selection": text[:200],
            "detail": f"{len(text)} chars selected" if text else "cursor"}


def _outlook_ctx(ol: Any) -> dict | None:
    insp = _call0(ol, "ActiveInspector")
    if insp is not None:
        item = _g(insp, "CurrentItem")
        sent = bool(_g(item, "Sent", False))
        return {"open": True, "title": _s(_g(item, "Subject")) or "(no subject)",
                "compose": not sent, "detail": "composing" if not sent else "reading"}
    exp = _call0(ol, "ActiveExplorer")
    sel = _g(exp, "Selection") if exp is not None else None
    if sel is not None and _g(sel, "Count", 0):
        item = sel.Item(1)
        return {"open": True, "title": _s(_g(item, "Subject")), "compose": False, "detail": "selected email"}
    return {"open": True, "title": None, "compose": False, "detail": "no email selected"}


def _call0(obj: Any, name: str) -> Any:
    try:
        f = getattr(obj, name)
        return f() if callable(f) else f
    except Exception:
        return None


def _active_presentation(pp: Any) -> Any:
    try:
        if _g(_g(pp, "Presentations"), "Count", 0) == 0:
            return None
        return pp.ActivePresentation
    except Exception:
        return None


def _active_slide_index(pp: Any, pres: Any) -> int:
    try:
        return int(pp.ActiveWindow.View.Slide.SlideIndex)
    except Exception:
        try:
            return int(pp.ActiveWindow.Selection.SlideRange.SlideIndex)
        except Exception:
            return 1 if _g(_g(pres, "Slides"), "Count", 0) else 0


def active_context() -> dict:
    """Which Office apps are open and what is active in each (SPEC §18.1)."""
    if not BRIDGE.supported():
        return {"available": False, "reason": "Live Office needs Windows with Microsoft Office.", "apps": {},
                "primary": None}

    def run():
        apps: dict[str, dict] = {}
        for key, fn in (("excel", _excel_ctx), ("powerpoint", _ppt_ctx), ("word", _word_ctx),
                        ("outlook", _outlook_ctx)):
            obj = BRIDGE.running(key)
            if obj is None:
                continue
            try:
                apps[key] = fn(obj) or {"open": True}
            except Exception as e:
                apps[key] = {"open": True, "error": str(e)[:200]}
        return apps

    apps = BRIDGE.call(run)
    fg = BRIDGE.foreground_app()
    with_doc = [k for k, v in apps.items() if v.get("title")]
    primary = fg if fg in apps else (with_doc[0] if with_doc else (next(iter(apps), None)))
    return {"available": True, "apps": apps, "primary": primary,
            "label": _label(primary, apps.get(primary)) if primary else None}


def _label(app: str, info: dict | None) -> str:
    if not info or not info.get("title"):
        return f"{APP_LABEL[app]} (nothing open)"
    if app == "excel":
        return f"{info['title']} ({info.get('sheet')})"
    if app == "powerpoint":
        return f"{info['title']} (Slide {info.get('slide')})"
    if app == "outlook":
        return f"Email: {info['title']}"
    return info["title"]


class ContextArgs(BaseModel):
    pass


@tool("office_get_active_context", tier=1, risk="read", group="office_live", available=_available,
      summarize=lambda a: "Check open Office files")
def office_get_active_context(ctx: ToolContext, a: ContextArgs) -> ToolResult:
    """See which Excel workbook, PowerPoint slide, Word document or Outlook email is open right now."""
    info = active_context()
    if not info["apps"]:
        return ToolResult(False, "No Office app is open (Excel, PowerPoint, Word or Outlook).")
    parts = [f"{APP_LABEL[k]}: {_label(k, v)}" for k, v in info["apps"].items()]
    return ToolResult(True, "; ".join(parts), data=info)


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------
def _xl() -> Any:
    return BRIDGE.active("excel")


def _xl_sheet(xl: Any, sheet: str | None) -> tuple[Any, Any]:
    wb = _g(xl, "ActiveWorkbook")
    if wb is None:
        raise OfficeNotOpen("Excel is open but no workbook is. Open the workbook and try again.")
    if not sheet:
        return wb, xl.ActiveSheet
    try:
        return wb, wb.Worksheets(sheet)
    except Exception:
        raise OfficeNotOpen(f"There is no sheet named '{sheet}' in {wb.Name}") from None


def _used(ws: Any) -> tuple[int, int, int, int]:
    ur = ws.UsedRange
    r1, c1 = int(ur.Row), int(ur.Column)
    return r1, c1, r1 + int(ur.Rows.Count) - 1, c1 + int(ur.Columns.Count) - 1


def _formula_cells(ws: Any, r1: int, c1: int, r2: int, c2: int, limit: int = 2000) -> list[str]:
    rng = ws.Range(a1(r1, c1, r2, c2))
    hf = _g(rng, "HasFormula")
    if hf is False:
        return []
    out = []
    grid = _grid(rng.Formula)
    for i, row in enumerate(grid):
        for j, f in enumerate(row):
            if isinstance(f, str) and f.startswith("="):
                out.append(a1(r1 + i, c1 + j))
                if len(out) >= limit:
                    return out
    return out


class XlInspectArgs(BaseModel):
    sheet: Optional[str] = Field(None, description="Sheet name (default: the active sheet)")
    max_rows: int = Field(30, ge=1, le=500)


@tool("excel_live_inspect", tier=1, risk="read", group="excel_live", available=_available,
      summarize=lambda a: "Look at the open Excel sheet")
def excel_live_inspect(ctx: ToolContext, a: XlInspectArgs) -> ToolResult:
    """Read the workbook that is OPEN in Excel: active sheet, used range, current selection, headers, preview rows
    and which cells contain formulas. Use this instead of excel_inspect when the user is working in Excel."""

    def run():
        xl = _xl()
        wb, ws = _xl_sheet(xl, a.sheet)
        r1, c1, r2, c2 = _used(ws)
        last = min(r2, r1 + a.max_rows)
        values = [[_cell(v) for v in row] for row in _grid(ws.Range(a1(r1, c1, last, c2)).Value)]
        sel = _g(xl, "Selection")
        sel_addr = _s(_g(sel, "Address")).replace("$", "") if sel is not None else ""
        sel_vals = None
        if sel_addr:
            try:
                sr1, sc1, sr2, sc2 = parse_range(sel_addr)
                if (sr2 - sr1 + 1) * (sc2 - sc1 + 1) <= 400:
                    sel_vals = [[_cell(v) for v in row] for row in _grid(sel.Value)]
            except Exception:
                pass
        sheets = [wb.Worksheets(i).Name for i in range(1, int(wb.Worksheets.Count) + 1)]
        return {"workbook": _s(wb.Name), "path": _s(_g(wb, "FullName")), "sheet": _s(ws.Name), "sheets": sheets,
                "used_range": a1(r1, c1, r2, c2), "rows": r2 - r1 + 1, "columns": c2 - c1 + 1,
                "header": values[0] if values else [], "preview": values[1:], "selection": sel_addr,
                "selection_values": sel_vals, "formula_cells": _formula_cells(ws, r1, c1, r2, c2, 200)}

    d = BRIDGE.call(run)
    header = [str(h) if h is not None else "" for h in d["header"]]
    return ToolResult(True, f"{d['workbook']} › {d['sheet']}: {d['rows']} rows × {d['columns']} columns "
                            f"({d['used_range']}), selection {d['selection'] or '-'}",
                      data=d, preview=table_preview(header, d["preview"], d["path"] or d["workbook"], d["sheet"]))


class XlOp(BaseModel):
    op: Literal["write", "formula", "format", "autofit", "highlight_rows", "total_row", "add_sheet", "clear"]
    range: Optional[str] = Field(None, description="A1 range, e.g. B2 or A1:D10 (start cell for write)")
    values: Optional[list[list[Any]]] = Field(None, description="write/add_sheet: rows of values")
    formula: Optional[str] = Field(None, description="formula: e.g. =B2*C2 (filled relatively over the range)")
    bold: Optional[bool] = None
    italic: Optional[bool] = None
    fill: Optional[str] = Field(None, description="Colour name (yellow, green, red, blue, grey) or #RRGGBB")
    font_color: Optional[str] = None
    number_format: Optional[str] = Field(None, description="e.g. #,##0.00 or 0% or yyyy-mm-dd")
    column: Optional[str] = Field(None, description="highlight_rows: header name or column letter")
    equals: Optional[Union[str, float]] = None
    contains: Optional[str] = None
    gt: Optional[float] = None
    lt: Optional[float] = None
    columns: Optional[list[str]] = Field(None, description="total_row: headers to sum (default: numeric columns)")
    name: Optional[str] = Field(None, description="add_sheet: new sheet name")


class XlEditArgs(BaseModel):
    sheet: Optional[str] = Field(None, description="Sheet name (default: the active sheet)")
    operations: list[XlOp] = Field(..., min_length=1)


def _target_of(op: XlOp) -> tuple[int, int, int, int] | None:
    if op.op == "write" and op.range and op.values:
        r1, c1, _, _ = parse_range(op.range)
        return r1, c1, r1 + len(op.values) - 1, c1 + max(len(r) for r in op.values) - 1
    if op.op == "formula" and op.range:
        return parse_range(op.range)
    return None


def _xl_classify(ctx: ToolContext, a: XlEditArgs) -> tuple[int, str]:
    if any(o.op == "clear" for o in a.operations):
        return 3, "overwrite"
    targets = [t for t in (_target_of(o) for o in a.operations) if t]
    if not targets:
        return 2, "edit"

    def run():
        _, ws = _xl_sheet(_xl(), a.sheet)
        return any(_formula_cells(ws, *t, limit=1) for t in targets)

    try:
        return (3, "overwrite") if BRIDGE.call(run) else (2, "edit")
    except OfficeNotOpen:
        return 2, "edit"


def _xl_describe(ctx: ToolContext, a: XlEditArgs) -> dict:
    lines = []
    for o in a.operations:
        t = _target_of(o)
        lines.append(f"{o.op} {o.range or o.name or o.column or ''}".strip() + (f" ({a1(*t)})" if t else ""))
    tier, _ = _xl_classify(ctx, a)
    note = "Overwrites formulas or clears cells. " if tier == 3 else ""
    return {"title": f"Edit the open Excel workbook ({len(a.operations)} change(s))",
            "details": {"changes": lines, "note": note + CTRL_Z["excel"]}}


def _header_col(header: list, c1: int, column: str) -> int:
    for j, h in enumerate(header):
        if str(h).strip().lower() == column.strip().lower():
            return c1 + j
    if re.fullmatch(r"[A-Za-z]{1,3}", column.strip()):
        return col_num(column.strip())
    raise ValueError(f"column '{column}' not found in the header row ({', '.join(str(h) for h in header)})")


def _apply_xl_op(xl: Any, wb: Any, ws: Any, o: XlOp) -> str:
    if o.op == "write":
        if not (o.range and o.values):
            raise ValueError("write needs range (start cell) and values")
        r1, c1, r2, c2 = _target_of(o)  # type: ignore[misc]
        width = c2 - c1 + 1
        rows = [list(r) + [None] * (width - len(r)) for r in o.values]
        ws.Range(a1(r1, c1, r2, c2)).Value = tuple(tuple(r) for r in rows)
        return f"wrote {len(rows)}×{width} at {a1(r1, c1, r2, c2)}"
    if o.op == "formula":
        if not (o.range and o.formula):
            raise ValueError("formula needs range and formula")
        f = o.formula if o.formula.startswith("=") else "=" + o.formula
        ws.Range(o.range).Formula = f
        return f"formula {f} in {o.range}"
    if o.op == "format":
        if not o.range:
            raise ValueError("format needs range")
        rng = ws.Range(o.range)
        if o.bold is not None:
            rng.Font.Bold = o.bold
        if o.italic is not None:
            rng.Font.Italic = o.italic
        if o.fill:
            rng.Interior.Color = bgr(o.fill)
        if o.font_color:
            rng.Font.Color = bgr(o.font_color)
        if o.number_format:
            rng.NumberFormat = o.number_format
        return f"formatted {o.range}"
    if o.op == "autofit":
        r1, c1, r2, c2 = parse_range(o.range) if o.range else _used(ws)
        ws.Range(a1(r1, c1, r2, c2)).Columns.AutoFit()
        return "auto-fit columns"
    if o.op == "highlight_rows":
        if not o.column:
            raise ValueError("highlight_rows needs column")
        r1, c1, r2, c2 = _used(ws)
        grid = _grid(ws.Range(a1(r1, c1, r2, c2)).Value)
        col = _header_col(grid[0], c1, o.column) - c1
        color = bgr(o.fill or "yellow")
        hits = 0
        for i, row in enumerate(grid[1:], start=1):
            v = row[col] if col < len(row) else None
            ok = True
            if o.equals is not None:
                ok = ok and (str(_cell(v)).strip().lower() == str(_cell(o.equals)).strip().lower())
            if o.contains is not None:
                ok = ok and o.contains.lower() in _s(v).lower()
            if o.gt is not None or o.lt is not None:
                try:
                    num = float(v)
                    ok = ok and (o.gt is None or num > o.gt) and (o.lt is None or num < o.lt)
                except (TypeError, ValueError):
                    ok = False
            if ok:
                ws.Range(a1(r1 + i, c1, r1 + i, c2)).Interior.Color = color
                hits += 1
        return f"highlighted {hits} row(s)"
    if o.op == "total_row":
        r1, c1, r2, c2 = _used(ws)
        grid = _grid(ws.Range(a1(r1, c1, r2, c2)).Value)
        header = grid[0]
        if o.columns:
            cols = [_header_col(header, c1, c) for c in o.columns]
        else:
            cols = [c1 + j for j in range(len(header))
                    if any(isinstance(r[j], (int, float)) and not isinstance(r[j], bool) for r in grid[1:])]
        if not cols:
            raise ValueError("no numeric columns to total — name them in 'columns'")
        tr = r2 + 1
        ws.Cells(tr, c1).Value = "Total"
        for c in cols:
            ws.Cells(tr, c).Formula = f"=SUM({a1(r1 + 1, c)}:{a1(r2, c)})"
        ws.Range(a1(tr, c1, tr, c2)).Font.Bold = True
        return f"total row at row {tr}"
    if o.op == "add_sheet":
        name = (o.name or "Summary")[:31]
        new = wb.Worksheets.Add(After=wb.Worksheets(wb.Worksheets.Count))
        new.Name = name
        if o.values:
            width = max(len(r) for r in o.values)
            rows = [list(r) + [None] * (width - len(r)) for r in o.values]
            new.Range(a1(1, 1, len(rows), width)).Value = tuple(tuple(r) for r in rows)
            new.Range(a1(1, 1, 1, width)).Font.Bold = True
        return f"added sheet {name}"
    if o.op == "clear":
        if not o.range:
            raise ValueError("clear needs range")
        ws.Range(o.range).ClearContents()
        return f"cleared {o.range}"
    raise ValueError(f"unknown operation {o.op}")


@tool("excel_live_edit", tier=2, risk="edit", group="excel_live", available=_available, classify=_xl_classify,
      describe=_xl_describe, summarize=lambda a: f"Edit open workbook ({len(a.operations)} change(s))")
def excel_live_edit(ctx: ToolContext, a: XlEditArgs) -> ToolResult:
    """Edit the workbook that is OPEN in Excel, live: write values or formulas, format cells (bold, fill colour,
    number format), auto-fit columns, highlight rows matching a condition, add a total row, add a sheet, or clear a
    range. The file is not saved — the user sees the changes immediately."""

    def run():
        xl = _xl()
        wb, ws = _xl_sheet(xl, a.sheet)
        snap = take_snapshot("excel", wb)
        done = []
        for o in a.operations:
            try:
                done.append(_apply_xl_op(xl, wb, ws, o))
            except ValueError as e:
                done.append(f"skipped {o.op}: {e}")
        r1, c1, r2, c2 = _used(ws)
        grid = [[_cell(v) for v in row] for row in _grid(ws.Range(a1(r1, c1, min(r2, r1 + 30), c2)).Value)]
        return _s(wb.Name), _s(ws.Name), done, snap, grid

    tier, _ = _xl_classify(ctx, a)  # before the edit (it reads formulas); never call it from inside run()
    name, sheet, done, snap, grid = BRIDGE.call(run)
    op_id = _record(ctx, "excel_live_edit", tier, "excel", a.model_dump(exclude_none=True),
                    f"Edited {name} › {sheet} live: " + "; ".join(done), snap)
    header = [str(h) if h is not None else "" for h in (grid[0] if grid else [])]
    return ToolResult(True, f"Updated {name} › {sheet}: " + "; ".join(done) + ". " + CTRL_Z["excel"],
                      data={"workbook": name, "sheet": sheet, "changes": done, "snapshot": snap[0]}, op_id=op_id,
                      preview=table_preview(header, grid[1:], name, sheet))


# ---------------------------------------------------------------------------
# PowerPoint
# ---------------------------------------------------------------------------
TITLE_TYPES = {1, 3}  # ppPlaceholderTitle, ppPlaceholderCenterTitle


def _pp() -> tuple[Any, Any]:
    pp = BRIDGE.active("powerpoint")
    pres = _active_presentation(pp)
    if pres is None:
        raise OfficeNotOpen("PowerPoint is open but no presentation is. Open the deck and try again.")
    return pp, pres


def _is_title(shape: Any) -> bool:
    try:
        return int(shape.PlaceholderFormat.Type) in TITLE_TYPES
    except Exception:
        return False


def _shapes(slide: Any) -> list[Any]:
    sh = slide.Shapes
    return [sh.Item(i) for i in range(1, int(sh.Count) + 1)]


def _title_shape(slide: Any) -> Any:
    for s in _shapes(slide):
        if _is_title(s):
            return s
    return None


def _body_shape(slide: Any) -> Any:
    for s in _shapes(slide):
        if not _is_title(s) and _g(s, "HasTextFrame") and not _g(s, "HasTable", False):
            return s
    return None


def _paragraphs(shape: Any) -> list[dict]:
    tr = shape.TextFrame.TextRange
    out = []
    n = int(tr.Paragraphs().Count)
    for i in range(1, n + 1):
        p = tr.Paragraphs(i)
        t = _s(p.Text).strip("\r\n\v ")
        if t:
            out.append({"text": t, "level": max(0, int(_g(p, "IndentLevel", 1)) - 1)})
    return out


def _slide_info(slide: Any) -> dict:
    t = _title_shape(slide)
    body, tables = [], []
    for s in _shapes(slide):
        if s is t:
            continue
        if _g(s, "HasTable", False):
            tb = s.Table
            rows = [[_s(tb.Cell(r, c).Shape.TextFrame.TextRange.Text) for c in range(1, int(tb.Columns.Count) + 1)]
                    for r in range(1, int(tb.Rows.Count) + 1)]
            tables.append({"columns": rows[0] if rows else [], "rows": rows[1:]})
        elif _g(s, "HasTextFrame", False):
            body += _paragraphs(s)
    notes = ""
    try:
        notes = _s(slide.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text).strip()
    except Exception:
        pass
    return {"index": int(slide.SlideIndex), "title": _s(t.TextFrame.TextRange.Text).strip() if t else "",
            "bullets": body, "tables": tables, "notes": notes}


class PpInspectArgs(BaseModel):
    slide: Optional[int] = Field(None, description="Slide number (default: the slide shown in PowerPoint)")


@tool("ppt_live_inspect", tier=1, risk="read", group="ppt_live", available=_available,
      summarize=lambda a: "Look at the open PowerPoint slide")
def ppt_live_inspect(ctx: ToolContext, a: PpInspectArgs) -> ToolResult:
    """Read the presentation that is OPEN in PowerPoint: the current slide (title, bullets, tables, speaker notes)
    and the outline (title of every slide)."""

    def run():
        pp, pres = _pp()
        idx = a.slide or _active_slide_index(pp, pres)
        count = int(pres.Slides.Count)
        if not 1 <= idx <= count:
            raise OfficeNotOpen(f"Slide {idx} doesn't exist (the deck has {count} slides)")
        outline = []
        for i in range(1, count + 1):
            t = _title_shape(pres.Slides(i))
            outline.append({"index": i, "title": _s(t.TextFrame.TextRange.Text).strip() if t else ""})
        return {"presentation": _s(pres.Name), "path": _s(_g(pres, "FullName")), "slides": count,
                "slide": _slide_info(pres.Slides(idx)), "outline": outline}

    d = BRIDGE.call(run)
    s = d["slide"]
    text = f"Slide {s['index']}: {s['title']}\n" + "\n".join("  " * b["level"] + "• " + b["text"] for b in s["bullets"])
    if s["notes"]:
        text += f"\n[notes] {s['notes']}"
    return ToolResult(True, f"{d['presentation']}: slide {s['index']} of {d['slides']} — '{s['title']}'", data=d,
                      preview=text_preview(text, d["path"] or d["presentation"]))


class PpBullet(BaseModel):
    text: str
    level: int = Field(0, ge=0, le=4)


class PpOp(BaseModel):
    op: Literal["set_title", "set_bullets", "append_bullets", "set_notes", "add_slide", "tidy"]
    text: Optional[str] = Field(None, description="set_title / set_notes")
    bullets: Optional[list[Union[str, PpBullet]]] = None
    title: Optional[str] = Field(None, description="add_slide: title of the new slide")
    after: Optional[int] = Field(None, description="add_slide: insert after this slide (default: current slide)")
    font: Optional[str] = Field(None, description="tidy: font name, e.g. Calibri")
    size: Optional[int] = Field(None, ge=8, le=60, description="tidy: body font size")


class PpEditArgs(BaseModel):
    slide: Optional[int] = Field(None, description="Slide number (default: the slide shown in PowerPoint)")
    operations: list[PpOp] = Field(..., min_length=1)


def _norm_bullets(items: list[Union[str, PpBullet]] | None) -> list[PpBullet]:
    return [b if isinstance(b, PpBullet) else PpBullet(text=str(b)) for b in (items or [])]


def _set_bullets(shape: Any, bullets: list[PpBullet], append: bool = False) -> None:
    tr = shape.TextFrame.TextRange
    existing = _paragraphs(shape) if append else []
    allb = [PpBullet(**e) for e in existing] + bullets
    tr.Text = "\r".join(b.text for b in allb)
    for i, b in enumerate(allb, start=1):
        try:
            tr.Paragraphs(i).IndentLevel = b.level + 1
        except Exception:
            pass


def _apply_pp_op(pres: Any, slide: Any, o: PpOp) -> tuple[str, Any]:
    if o.op == "set_title":
        t = _title_shape(slide)
        if t is None:
            raise ValueError("this slide has no title placeholder")
        t.TextFrame.TextRange.Text = o.text or ""
        return f"title → '{o.text}'", slide
    if o.op in ("set_bullets", "append_bullets"):
        body = _body_shape(slide)
        if body is None:
            body = slide.Shapes.AddTextbox(1, 60, 130, 840, 380)  # msoTextOrientationHorizontal
        _set_bullets(body, _norm_bullets(o.bullets), append=o.op == "append_bullets")
        return f"{len(o.bullets or [])} bullet(s) {'added' if o.op == 'append_bullets' else 'set'}", slide
    if o.op == "set_notes":
        slide.NotesPage.Shapes.Placeholders(2).TextFrame.TextRange.Text = o.text or ""
        return "speaker notes updated", slide
    if o.op == "add_slide":
        after = o.after or int(slide.SlideIndex)
        new = pres.Slides.Add(after + 1, 2)  # ppLayoutText (title + bullets)
        t = _title_shape(new)
        if t is not None:
            t.TextFrame.TextRange.Text = o.title or ""
        if o.bullets:
            body = _body_shape(new)
            if body is not None:
                _set_bullets(body, _norm_bullets(o.bullets))
        return f"added slide {after + 1} '{o.title or ''}'", new
    if o.op == "tidy":
        n = 0
        for s in _shapes(slide):
            if not _g(s, "HasTextFrame", False):
                continue
            f = s.TextFrame.TextRange.Font
            if o.font:
                f.Name = o.font
            if o.size and not _is_title(s):
                f.Size = o.size
            n += 1
        return f"tidied {n} text box(es)", slide
    raise ValueError(f"unknown operation {o.op}")


@tool("ppt_live_edit", tier=2, risk="edit", group="ppt_live", available=_available,
      describe=lambda c, a: {"title": f"Edit the open presentation ({len(a.operations)} change(s))",
                             "details": {"changes": [o.op for o in a.operations], "note": CTRL_Z["powerpoint"]}},
      summarize=lambda a: f"Edit open deck ({len(a.operations)} change(s))")
def ppt_live_edit(ctx: ToolContext, a: PpEditArgs) -> ToolResult:
    """Edit the presentation that is OPEN in PowerPoint, live: change the slide title, replace or add bullets,
    write speaker notes, insert a new slide after the current one, or tidy fonts. The file is not saved."""

    def run():
        pp, pres = _pp()
        idx = a.slide or _active_slide_index(pp, pres)
        if not 1 <= idx <= int(pres.Slides.Count):
            raise OfficeNotOpen(f"Slide {idx} doesn't exist")
        slide = pres.Slides(idx)
        snap = take_snapshot("powerpoint", pres)
        done = []
        for o in a.operations:
            try:
                msg, slide = _apply_pp_op(pres, slide, o)
                done.append(msg)
            except ValueError as e:
                done.append(f"skipped {o.op}: {e}")
        return _s(pres.Name), _slide_info(slide), done, snap

    name, info, done, snap = BRIDGE.call(run)
    op_id = _record(ctx, "ppt_live_edit", 2, "powerpoint", a.model_dump(exclude_none=True),
                    f"Edited {name} live: " + "; ".join(done), snap)
    text = f"Slide {info['index']}: {info['title']}\n" + "\n".join(
        "  " * b["level"] + "• " + b["text"] for b in info["bullets"])
    return ToolResult(True, f"Updated {name}: " + "; ".join(done) + ". " + CTRL_Z["powerpoint"],
                      data={"presentation": name, "slide": info, "changes": done, "snapshot": snap[0]}, op_id=op_id,
                      preview=text_preview(text, name))


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------
WD_STYLE = {"normal": -1, "h1": -2, "h2": -3, "h3": -4, "bullet": -49, "number": -50}


def _wd() -> tuple[Any, Any]:
    wd = BRIDGE.active("word")
    doc = _g(wd, "ActiveDocument")
    if doc is None:
        raise OfficeNotOpen("Word is open but no document is. Open the document and try again.")
    return wd, doc


class WdInspectArgs(BaseModel):
    around: int = Field(3, ge=0, le=20, description="Paragraphs to show before and after the cursor")


@tool("word_live_inspect", tier=1, risk="read", group="word_live", available=_available,
      summarize=lambda a: "Look at the open Word document")
def word_live_inspect(ctx: ToolContext, a: WdInspectArgs) -> ToolResult:
    """Read the document that is OPEN in Word: its name, the selected text, the paragraphs around the cursor and the
    heading outline."""

    def run():
        wd, doc = _wd()
        sel = wd.Selection
        pos = int(_g(sel, "Start", 0))
        paras = doc.Paragraphs
        n = min(int(paras.Count), 3000)
        items, cur = [], 0
        for i in range(1, n + 1):
            p = paras.Item(i)
            rng = p.Range
            txt = _s(rng.Text).rstrip("\r\a")
            lvl = int(_g(p, "OutlineLevel", 10))
            items.append({"i": i, "text": txt, "level": lvl})
            if int(rng.Start) <= pos:
                cur = len(items) - 1
        lo, hi = max(0, cur - a.around), min(len(items), cur + a.around + 1)
        return {"document": _s(doc.Name), "path": _s(_g(doc, "FullName")), "paragraphs": len(items),
                "selection": _s(sel.Text).strip()[:4000], "cursor_paragraph": cur + 1,
                "around": [x["text"] for x in items[lo:hi]],
                "outline": [{"level": x["level"], "text": x["text"][:120]} for x in items if x["level"] < 10][:80]}

    d = BRIDGE.call(run)
    text = "\n".join(d["around"])
    return ToolResult(True, f"{d['document']}: {d['paragraphs']} paragraph(s); "
                            f"{'selection: ' + d['selection'][:80] if d['selection'] else 'cursor in paragraph ' + str(d['cursor_paragraph'])}",
                      data=d, preview=text_preview(text, d["path"] or d["document"]))


class WdOp(BaseModel):
    op: Literal["insert_text", "replace_selection", "insert_table"]
    text: Optional[str] = Field(None, description="Simple Markdown: # headings, - bullets, 1. numbered, **bold**")
    at: Literal["cursor", "end"] = "cursor"
    columns: Optional[list[str]] = None
    rows: Optional[list[list[Any]]] = None


class WdEditArgs(BaseModel):
    operations: list[WdOp] = Field(..., min_length=1)


def _md_paragraphs(text: str) -> list[tuple[str, str]]:
    out = []
    for line in (text or "").splitlines():
        s = line.rstrip()
        if not s.strip():
            continue
        m = re.match(r"^(#{1,3})\s+(.*)", s.strip())
        if m:
            out.append((f"h{len(m.group(1))}", m.group(2)))
        elif re.match(r"^\s*[-*•]\s+", s):
            out.append(("bullet", re.sub(r"^\s*[-*•]\s+", "", s)))
        elif re.match(r"^\s*\d+[.)]\s+", s):
            out.append(("number", re.sub(r"^\s*\d+[.)]\s+", "", s)))
        else:
            out.append(("normal", s.strip()))
    return out


def _insert_paragraphs(doc: Any, pos: int, text: str) -> int:
    """Insert Markdown-ish paragraphs at ``pos``; returns the end position."""
    for style, content in _md_paragraphs(text):
        plain = content.replace("**", "")
        rng = doc.Range(pos, pos)
        rng.InsertAfter(plain + "\r")
        try:
            rng.Style = doc.Styles(WD_STYLE[style])
        except Exception:
            pass
        # **bold** spans
        offset = 0
        for m in re.finditer(r"\*\*(.+?)\*\*", content):
            start = m.start() - offset
            offset += 4
            try:
                doc.Range(pos + start, pos + start + len(m.group(1))).Bold = True
            except Exception:
                pass
        pos = int(rng.End)
    return pos


def _apply_wd_op(wd: Any, doc: Any, o: WdOp) -> str:
    pos = int(doc.Content.End) - 1 if o.at == "end" else int(wd.Selection.Start)
    if o.op == "insert_text":
        if not o.text:
            raise ValueError("insert_text needs text")
        _insert_paragraphs(doc, pos, o.text)
        return f"inserted {len(_md_paragraphs(o.text))} paragraph(s) at the {o.at}"
    if o.op == "replace_selection":
        sel = wd.Selection
        if int(sel.Start) == int(sel.End):
            _insert_paragraphs(doc, int(sel.Start), o.text or "")
            return "nothing was selected — inserted at the cursor"
        sel.Range.Text = (o.text or "").replace("**", "")
        return "replaced the selected text"
    if o.op == "insert_table":
        cols = o.columns or []
        rows = o.rows or []
        if not cols:
            raise ValueError("insert_table needs columns")
        rng = doc.Range(pos, pos)
        tbl = doc.Tables.Add(rng, len(rows) + 1, len(cols))
        for c, h in enumerate(cols, start=1):
            tbl.Cell(1, c).Range.Text = str(h)
        for r, row in enumerate(rows, start=2):
            for c in range(1, len(cols) + 1):
                v = row[c - 1] if c - 1 < len(row) else ""
                tbl.Cell(r, c).Range.Text = "" if v is None else str(v)
        try:
            tbl.Borders.Enable = True
            tbl.Rows(1).Range.Bold = True
        except Exception:
            pass
        return f"inserted a {len(rows) + 1}×{len(cols)} table"
    raise ValueError(f"unknown operation {o.op}")


@tool("word_live_edit", tier=2, risk="edit", group="word_live", available=_available,
      describe=lambda c, a: {"title": f"Edit the open Word document ({len(a.operations)} change(s))",
                             "details": {"changes": [o.op for o in a.operations], "note": CTRL_Z["word"]}},
      summarize=lambda a: f"Edit open document ({len(a.operations)} change(s))")
def word_live_edit(ctx: ToolContext, a: WdEditArgs) -> ToolResult:
    """Edit the document that is OPEN in Word, live: insert formatted text (headings, bullets, **bold**) or a table at
    the cursor or at the end, or replace the selected text. The file is not saved."""

    def run():
        wd, doc = _wd()
        snap = take_snapshot("word", doc)
        done = []
        for o in a.operations:
            try:
                done.append(_apply_wd_op(wd, doc, o))
            except ValueError as e:
                done.append(f"skipped {o.op}: {e}")
        return _s(doc.Name), done, snap

    name, done, snap = BRIDGE.call(run)
    op_id = _record(ctx, "word_live_edit", 2, "word", a.model_dump(exclude_none=True),
                    f"Edited {name} live: " + "; ".join(done), snap)
    return ToolResult(True, f"Updated {name}: " + "; ".join(done) + ". " + CTRL_Z["word"],
                      data={"document": name, "changes": done, "snapshot": snap[0]}, op_id=op_id)


# ---------------------------------------------------------------------------
# Outlook compose window
# ---------------------------------------------------------------------------
class OlComposeArgs(BaseModel):
    subject: Optional[str] = Field(None, description="New subject")
    insert_text: Optional[str] = Field(None, description="Text to add at the top of the email body")
    replace_body: Optional[str] = Field(None, description="Replace the whole body (needs approval)")
    add_to: list[str] = Field(default_factory=list)
    add_cc: list[str] = Field(default_factory=list)


def _compose_item() -> Any:
    ol = BRIDGE.active("outlook")
    insp = _call0(ol, "ActiveInspector")
    item = _g(insp, "CurrentItem") if insp is not None else None
    if item is None or bool(_g(item, "Sent", False)):
        raise OfficeNotOpen("No email is being written in Outlook. Open a new email or reply window and try again.")
    return item


@tool("outlook_live_compose", tier=2, risk="edit", group="outlook_live", available=_available,
      classify=lambda c, a: (3, "overwrite") if a.replace_body is not None else (2, "edit"),
      describe=lambda c, a: {"title": "Edit the email you are writing in Outlook",
                             "details": {k: v for k, v in a.model_dump().items() if v},
                             "preview": {"kind": "email", "subject": a.subject or "", "to": a.add_to, "cc": a.add_cc,
                                         "body_text": a.replace_body or a.insert_text or "", "attachments": []}},
      summarize=lambda a: "Edit the open email")
def outlook_live_compose(ctx: ToolContext, a: OlComposeArgs) -> ToolResult:
    """Edit the email that is OPEN for writing in Outlook (new message or reply window): change the subject, add text
    at the top, replace the body, or add recipients. It never sends."""

    def run():
        item = _compose_item()
        done = []
        if a.subject is not None:
            item.Subject = a.subject
            done.append("subject")
        body_html = _s(_g(item, "HTMLBody"))
        if a.replace_body is not None:
            if body_html:
                item.HTMLBody = "<html><body>" + _html_paras(a.replace_body) + "</body></html>"
            else:
                item.Body = a.replace_body
            done.append("body replaced")
        elif a.insert_text:
            if body_html:
                m = re.search(r"<body[^>]*>", body_html, re.I)
                at = m.end() if m else 0
                item.HTMLBody = body_html[:at] + _html_paras(a.insert_text) + body_html[at:]
            else:
                item.Body = a.insert_text + "\r\n\r\n" + _s(_g(item, "Body"))
            done.append("text added at the top")
        for addr, kind in [(x, 1) for x in a.add_to] + [(x, 2) for x in a.add_cc]:
            item.Recipients.Add(addr).Type = kind
            done.append(f"{'to' if kind == 1 else 'cc'} {addr}")
        return _s(_g(item, "Subject")), done

    subject, done = BRIDGE.call(run)
    op = ctx.begin_op("outlook_live_compose", 3 if a.replace_body is not None else 2, a.model_dump())
    op_id = op.commit(f"Edited the open email '{subject}': " + ", ".join(done))
    return ToolResult(True, f"Updated the open email '{subject}': {', '.join(done) or 'no changes'}. "
                            + CTRL_Z["outlook"], data={"subject": subject, "changes": done}, op_id=op_id)


def _html_paras(text: str) -> str:
    return "".join(f"<p>{html.escape(p)}</p>" for p in text.split("\n") if p.strip())


# ---------------------------------------------------------------------------
# Save (Tier 3)
# ---------------------------------------------------------------------------
class SaveArgs(BaseModel):
    app: Literal["excel", "powerpoint", "word"]


def _doc_for(app: str) -> Any:
    if app == "excel":
        doc, _ = _xl_sheet(_xl(), None)
        return doc
    if app == "powerpoint":
        return _pp()[1]
    return _wd()[1]


@tool("office_live_save", tier=3, risk="overwrite", group="office_live", available=_available,
      describe=lambda c, a: {"title": f"Save the open {APP_LABEL[a.app]} file",
                             "details": {"note": "Overwrites the file on disk with what is open now."}},
      summarize=lambda a: f"Save open {APP_LABEL[a.app]} file")
def office_live_save(ctx: ToolContext, a: SaveArgs) -> ToolResult:
    """Save the open workbook / presentation / document to its file. Only when the user asked to save.
    Always requires approval."""

    def run():
        doc = _doc_for(a.app)
        if not _s(_g(doc, "Path")):
            raise OfficeNotOpen("This file has never been saved — use File › Save As in Office to choose a name.")
        doc.Save()
        return _s(doc.Name), _s(_g(doc, "FullName"))

    name, full = BRIDGE.call(run)
    op = ctx.begin_op("office_live_save", 3, a.model_dump())
    return ToolResult(True, f"Saved {name}", data={"path": full},
                      op_id=op.commit(f"Saved {name} (earlier live-edit snapshots can still be restored)"))
