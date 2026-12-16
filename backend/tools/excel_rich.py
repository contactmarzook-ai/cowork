"""Richer Excel output (SPEC §32.3): native charts and pivot-style summaries built from live formulas."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, Optional

from core.lazy import lazy_module
from pydantic import BaseModel, Field

from tools.base import ToolContext, ToolResult, tool
from tools.preview import table_preview

# heavy libraries load on first use, not at startup (SPEC §41.4)
_xl = lazy_module("openpyxl")
_xs = lazy_module("openpyxl.styles")
_xu = lazy_module("openpyxl.utils")
_xc = lazy_module("openpyxl.chart")


def _header_fill():
    return _xs.PatternFill("solid", fgColor="F2EEE6")

ChartType = Literal["column", "bar", "line", "pie", "scatter"]
AGG_FUNCS = {"sum": "SUMIFS", "count": "COUNTIFS", "average": "AVERAGEIFS", "min": "_xlfn.MINIFS",
             "max": "_xlfn.MAXIFS"}
MAX_KEYS = 200


def _xlsx(ctx: ToolContext, path: str):
    p = ctx.path(path, must_exist=True, for_write=True)
    if p.suffix.lower() != ".xlsx":
        raise ValueError("Only .xlsx workbooks are supported (save a CSV as .xlsx first with excel_transform)")
    return p


def make_chart(kind: str, title: str | None, ws, min_col: int, min_row: int, max_col: int, max_row: int,
               x_title: str | None = None, y_title: str | None = None):
    """A native chart over a block whose first row holds series names and first column the categories."""
    if kind == "pie":
        ch = _xc.PieChart()
        data = _xc.Reference(ws, min_col=min_col + 1, min_row=min_row, max_col=min_col + 1, max_row=max_row)
        ch.add_data(data, titles_from_data=True)
        ch.set_categories(_xc.Reference(ws, min_col=min_col, min_row=min_row + 1, max_row=max_row))
    elif kind == "scatter":
        ch = _xc.ScatterChart()
        ch.style = 13
        xs = _xc.Reference(ws, min_col=min_col, min_row=min_row + 1, max_row=max_row)
        for c in range(min_col + 1, max_col + 1):
            ys = _xc.Reference(ws, min_col=c, min_row=min_row, max_row=max_row)
            s = _xc.Series(ys, xs, title_from_data=True)
            s.marker.symbol = "circle"
            s.graphicalProperties.line.noFill = True
            ch.series.append(s)
    else:
        ch = _xc.LineChart() if kind == "line" else _xc.BarChart()
        if kind in ("bar", "column"):
            ch.type = "bar" if kind == "bar" else "col"
        data = _xc.Reference(ws, min_col=min_col + 1, min_row=min_row, max_col=max_col, max_row=max_row)
        ch.add_data(data, titles_from_data=True)
        ch.set_categories(_xc.Reference(ws, min_col=min_col, min_row=min_row + 1, max_row=max_row))
    if title:
        ch.title = title
    if kind != "pie":
        if x_title:
            ch.x_axis.title = x_title
        if y_title:
            ch.y_axis.title = y_title
    ch.width, ch.height = 18, 9
    return ch


def _parse_range(rng: str) -> tuple[int, int, int, int]:
    from openpyxl.utils.cell import range_boundaries

    if not re.fullmatch(r"\$?[A-Za-z]{1,3}\$?\d+:\$?[A-Za-z]{1,3}\$?\d+", rng.strip()):
        raise ValueError("data_range must look like A1:C13")
    return range_boundaries(rng.replace("$", "").upper())  # min_col, min_row, max_col, max_row


class ChartArgs(BaseModel):
    path: str = Field(..., description=".xlsx workbook (edited in place, backed up)")
    data_range: str = Field(..., description="e.g. A1:C13 - header row + first column = categories")
    sheet: Optional[str] = None
    chart_type: ChartType = "column"
    title: Optional[str] = None
    anchor: Optional[str] = Field(None, description="Top-left cell; default: right of the data")


@tool("excel_add_chart", tier=2, risk="edit", group="excel_charts",
      summarize=lambda a: f"Add a {a.chart_type} chart to {Path(a.path).name}")
def excel_add_chart(ctx: ToolContext, a: ChartArgs) -> ToolResult:
    """Add a native, editable Excel chart over a range (column/bar/line/pie/scatter)."""
    try:
        return _add_chart(ctx, a)
    except ValueError as e:
        return ToolResult(False, str(e))


def _add_chart(ctx: ToolContext, a: ChartArgs) -> ToolResult:
    p = _xlsx(ctx, a.path)
    wb = _xl.load_workbook(p)
    if a.sheet and a.sheet not in wb.sheetnames:
        return ToolResult(False, f"No sheet '{a.sheet}'. Sheets: {', '.join(wb.sheetnames)}")
    ws = wb[a.sheet] if a.sheet else wb.worksheets[0]
    min_col, min_row, max_col, max_row = _parse_range(a.data_range)
    if max_row - min_row < 1 or (a.chart_type != "pie" and max_col <= min_col) or max_col < min_col + 1:
        return ToolResult(False, "The range needs a header row, a category column and at least one value column")
    ch = make_chart(a.chart_type, a.title, ws, min_col, min_row, max_col, max_row)
    anchor = (a.anchor or f"{_xu.get_column_letter(max_col + 2)}{min_row}").upper()
    op = ctx.begin_op("excel_add_chart", 2, a.model_dump())
    op.backup(p, "modified")
    ws.add_chart(ch, anchor)
    wb.save(p)
    msg = f"Added a {a.chart_type} chart ({a.data_range}) to {p.name} [{ws.title}] at {anchor}"
    return ToolResult(True, msg, data={"sheet": ws.title, "anchor": anchor, "charts": len(ws._charts)},
                      outputs=[str(p)], op_id=op.commit(msg))


class PivotArgs(BaseModel):
    path: str = Field(..., description=".xlsx workbook with the data (a new sheet is added)")
    rows: str = Field(..., description="Column to group by (one row per value)")
    values: str = Field(..., description="Column to summarise")
    agg: Literal["sum", "count", "average", "min", "max"] = "sum"
    columns: Optional[str] = Field(None, description="Optional column whose values become columns")
    sheet: Optional[str] = Field(None, description="Source sheet (default: first)")
    output_sheet: str = "Summary"
    chart: Optional[ChartType] = None


def _pivot_tier(ctx: ToolContext, a: PivotArgs) -> tuple[int, str]:
    p = ctx.path(a.path)
    if p.exists() and p.suffix.lower() == ".xlsx":
        try:
            from tools.excel import sheet_names

            if a.output_sheet in sheet_names(p):
                return 3, "overwrite"
        except Exception:
            pass
    return 2, "edit"


@tool("excel_pivot", tier=2, risk="edit", group="excel_charts", classify=_pivot_tier,
      summarize=lambda a: f"Summarise {a.values} by {a.rows} in {Path(a.path).name}")
def excel_pivot(ctx: ToolContext, a: PivotArgs) -> ToolResult:
    """Pivot-style summary on a new sheet using live SUMIFS/COUNTIFS formulas (updates when the data changes),
    with totals and an optional chart."""
    try:
        return _pivot(ctx, a)
    except ValueError as e:
        return ToolResult(False, str(e))


def _pivot(ctx: ToolContext, a: PivotArgs) -> ToolResult:
    p = _xlsx(ctx, a.path)
    wb = _xl.load_workbook(p)
    if a.sheet and a.sheet not in wb.sheetnames:
        return ToolResult(False, f"No sheet '{a.sheet}'. Sheets: {', '.join(wb.sheetnames)}")
    src = wb[a.sheet] if a.sheet else wb.worksheets[0]
    if src.title == a.output_sheet:
        return ToolResult(False, "output_sheet must differ from the source sheet")
    header = [str(c.value).strip() if c.value is not None else "" for c in src[1]]
    lower = [h.lower() for h in header]

    def col(name: str | None) -> int | None:
        if name is None:
            return None
        if name.strip().lower() not in lower:
            raise ValueError(f"No column '{name}'. Columns: {', '.join(h for h in header if h)}")
        return lower.index(name.strip().lower()) + 1

    rc, vc, cc = col(a.rows), col(a.values), col(a.columns)
    last = src.max_row
    if last < 2:
        return ToolResult(False, f"{src.title} has no data rows")

    def keys(c: int) -> list:
        seen: dict = {}
        for (v,) in src.iter_rows(min_row=2, max_row=last, min_col=c, max_col=c, values_only=True):
            if v is not None and str(v).strip() != "":
                seen.setdefault(v, None)
        return list(seen)

    row_keys = keys(rc)
    col_keys = keys(cc) if cc else []
    if len(row_keys) > MAX_KEYS or len(col_keys) > 50:
        return ToolResult(False, f"Too many groups ({len(row_keys)} rows/{len(col_keys)} columns) for a summary sheet")
    # computed values for the answer (the sheet itself holds formulas)
    import pandas as pd

    df = pd.DataFrame(list(src.iter_rows(min_row=2, max_row=last, values_only=True)), columns=header or None)
    vals_col, rows_col = header[vc - 1], header[rc - 1]
    pfunc = {"sum": "sum", "count": "count", "average": "mean", "min": "min", "max": "max"}[a.agg]
    if a.agg != "count":
        df[vals_col] = pd.to_numeric(df[vals_col], errors="coerce")
    if cc:
        table = df.pivot_table(index=rows_col, columns=header[cc - 1], values=vals_col, aggfunc=pfunc)
    else:
        table = df.groupby(rows_col)[vals_col].agg(pfunc).to_frame(f"{a.agg.title()} of {vals_col}")

    tier = 3 if a.output_sheet in wb.sheetnames else 2
    op = ctx.begin_op("excel_pivot", tier, a.model_dump())
    op.backup(p, "modified")
    if a.output_sheet in wb.sheetnames:
        del wb[a.output_sheet]
    out = wb.create_sheet(a.output_sheet)
    q = _xu.quote_sheetname(src.title)

    def rng(c: int) -> str:
        L = _xu.get_column_letter(c)
        return f"{q}!${L}$2:${L}${last}"

    func = AGG_FUNCS[a.agg]
    head = [rows_col] + ([str(k) for k in col_keys] if cc else [f"{a.agg.title()} of {vals_col}"])
    if cc and a.agg in ("sum", "count"):
        head.append("Total")
    out.append(head)
    for i, k in enumerate(row_keys, start=2):
        out.cell(i, 1, k)
        targets = col_keys if cc else [None]
        for j, _ck in enumerate(targets, start=2):
            crit = f"{rng(rc)},$A{i}" + (f",{rng(cc)},{_xu.get_column_letter(j)}$1" if cc else "")
            if a.agg == "count":
                formula = f"=COUNTIFS({crit})"
            else:
                formula = f"=IFERROR({func}({rng(vc)},{crit}),0)" if a.agg != "sum" else f"=SUMIFS({rng(vc)},{crit})"
            out.cell(i, j, formula)
        if cc and a.agg in ("sum", "count"):
            n = len(col_keys) + 1
            out.cell(i, n + 1, f"=SUM(B{i}:{_xu.get_column_letter(n)}{i})")
    total_row = len(row_keys) + 2
    if a.agg in ("sum", "count"):
        out.cell(total_row, 1, "Total")
        for j in range(2, len(head) + 1):
            L = _xu.get_column_letter(j)
            out.cell(total_row, j, f"=SUM({L}2:{L}{total_row - 1})")
        for c in out[total_row]:
            c.font = _xs.Font(bold=True)
    for c in out[1]:
        c.font = _xs.Font(bold=True)
        c.fill = _header_fill()
    if cc:  # column keys must match the criteria exactly: keep them as values, not text
        for j, key in enumerate(col_keys, start=2):
            out.cell(1, j, key)
    out.column_dimensions["A"].width = max(12, min(40, max(len(str(k)) for k in row_keys + [rows_col]) + 2))
    for j in range(2, len(head) + 1):
        out.column_dimensions[_xu.get_column_letter(j)].width = 16
        for i in range(2, total_row + 1):
            out.cell(i, j).number_format = "#,##0" if a.agg == "count" else "#,##0.00"
    out.freeze_panes = "B2"
    if a.chart:
        last_val_col = len(col_keys) + 1 if cc else 2
        ch = make_chart(a.chart, f"{a.agg.title()} of {vals_col} by {rows_col}", out, 1, 1, last_val_col,
                        len(row_keys) + 1)
        out.add_chart(ch, f"{_xu.get_column_letter(len(head) + 2)}2")
    wb.save(p)
    table = table.reset_index()
    rows = [[None if pd.isna(v) else (round(float(v), 2) if isinstance(v, float) else v) for v in r]
            for r in table.itertuples(index=False)]
    cols = [str(c) for c in table.columns]
    msg = f"Added sheet '{a.output_sheet}' to {p.name}: {a.agg} of {vals_col} by {rows_col}" + \
          (f" × {header[cc - 1]}" if cc else "") + (f" with a {a.chart} chart" if a.chart else "") + " (live formulas)"
    return ToolResult(True, msg, data={"sheet": a.output_sheet, "columns": cols, "rows": rows[:50]},
                      preview=table_preview(cols, rows[:50], str(p), a.output_sheet), outputs=[str(p)],
                      op_id=op.commit(msg))
