"""Excel engine (SPEC §6.3): inspect, read, safe transformations, formatted outputs."""
from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Optional

from core.lazy import lazy_module
from pydantic import BaseModel, Field

from core.errors import ValidationFailed
from tools.base import ToolContext, ToolResult, tool
from tools.preview import df_preview, table_preview

# heavy libraries load on first use, not at startup (SPEC §41.4)
np = lazy_module("numpy")
pd = lazy_module("pandas")
_xl = lazy_module("openpyxl")
_xs = lazy_module("openpyxl.styles")
_xu = lazy_module("openpyxl.utils")


def _header_fill():
    return _xs.PatternFill("solid", fgColor="DCE6F1")

EXCEL_EXT = {".xlsx", ".xlsm"}
TABLE_EXT = EXCEL_EXT | {".csv", ".tsv"}


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------
def sheet_names(path: Path) -> list[str]:
    if path.suffix.lower() in (".csv", ".tsv"):
        return [path.stem]
    wb = _xl.load_workbook(path, read_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def _guess_header(raw: pd.DataFrame) -> int:
    """Index of the header row among the first 10 rows."""
    best, best_score = 0, -1.0
    counts = raw.head(10).notna().sum(axis=1)
    if counts.empty:
        return 0
    maxc = counts.max()
    for i, row in raw.head(10).iterrows():
        vals = [v for v in row.tolist() if pd.notna(v)]
        if not vals or len(vals) < max(1, 0.5 * maxc):
            continue
        str_ratio = sum(isinstance(v, str) for v in vals) / len(vals)
        score = str_ratio * 2 + len(vals) / max(maxc, 1)
        if score > best_score + 0.3:
            best, best_score = int(i), score
        if str_ratio == 1.0 and len(vals) >= 0.8 * maxc:
            return int(i)
    return best


def _dedupe(cols: list[Any]) -> list[str]:
    out, seen = [], {}
    for i, c in enumerate(cols):
        name = str(c).strip() if c is not None and not (isinstance(c, float) and np.isnan(c)) else ""
        if isinstance(c, (datetime, date)):
            name = c.strftime("%Y-%m-%d")
        name = name or f"Column {i + 1}"
        if name in seen:
            seen[name] += 1
            name = f"{name} ({seen[name]})"
        else:
            seen[name] = 1
        out.append(name)
    return out


def read_df(path: Path, sheet: str | None = None, header_row: int | None = None) -> tuple[pd.DataFrame, str]:
    ext = path.suffix.lower()
    if ext in (".csv", ".tsv"):
        raw = None
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                raw = pd.read_csv(path, sep=None, engine="python", header=None, encoding=enc, dtype=object)
                break
            except UnicodeDecodeError:
                continue
        if raw is None:
            raise ValidationFailed(f"Could not decode {path.name}")
        name = path.stem
    elif ext in EXCEL_EXT:
        names = sheet_names(path)
        if sheet and sheet not in names:
            match = next((n for n in names if n.lower().strip() == sheet.lower().strip()), None)
            if not match:
                raise ValidationFailed(f"Sheet '{sheet}' not found. Sheets: {names}")
            sheet = match
        name = sheet or names[0]
        raw = pd.read_excel(path, sheet_name=name, header=None, engine="openpyxl")
    elif ext == ".xls":
        raise ValidationFailed("Old .xls files are not supported. Save it as .xlsx in Excel first.")
    else:
        raise ValidationFailed(f"{path.name} is not a spreadsheet (.xlsx/.csv)")
    raw = raw.dropna(how="all").dropna(axis=1, how="all")
    if raw.empty:
        return pd.DataFrame(), name
    h = (header_row - 1) if header_row else _guess_header(raw.reset_index(drop=True))
    raw = raw.reset_index(drop=True)
    df = raw.iloc[h + 1:].copy()
    df.columns = _dedupe(raw.iloc[h].tolist())
    df = df.reset_index(drop=True)
    df = df.infer_objects()
    if ext in (".csv", ".tsv"):
        for c in df.columns:
            if df[c].dtype == object:
                conv = pd.to_numeric(df[c], errors="coerce")
                if df[c].notna().any() and conv.notna().sum() == df[c].notna().sum():
                    df[c] = conv
    return df, name


def _col(df: pd.DataFrame, name: str) -> str:
    if name in df.columns:
        return name
    norm = {re.sub(r"\s+", " ", str(c)).strip().lower(): c for c in df.columns}
    key = re.sub(r"\s+", " ", str(name)).strip().lower()
    if key in norm:
        return norm[key]
    raise ValidationFailed(f"Column '{name}' not found. Columns: {list(df.columns)}")


# ---------------------------------------------------------------------------
# transformation language (no eval)
# ---------------------------------------------------------------------------
_OPERATORS = {"==": "eq", "=": "eq", "!=": "ne", "<>": "ne", ">": "gt", ">=": "gte", "<": "lt", "<=": "lte",
              "equals": "eq", "not_equals": "ne", "greater_than": "gt", "less_than": "lt"}


def _num(s: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(s):
        return s
    cleaned = s.astype(str).str.replace(r"[,\s$€£₹]", "", regex=True).str.replace(r"^\((.*)\)$", r"-\1", regex=True)
    return pd.to_numeric(cleaned, errors="coerce")


def _operand(df: pd.DataFrame, x: Any) -> Any:
    if isinstance(x, dict):
        if "value" in x:
            return x["value"]
        if "column" in x:
            return _num(df[_col(df, x["column"])]) if x.get("numeric", True) else df[_col(df, x["column"])]
        return _expr(df, x)
    if isinstance(x, str):
        try:
            c = _col(df, x)
            s = df[c]
            return s if not pd.api.types.is_object_dtype(s) or _num(s).notna().mean() < 0.5 else _num(s)
        except ValidationFailed:
            return x
    return x


def _expr(df: pd.DataFrame, e: dict) -> Any:
    op = e.get("op")
    left, right = _operand(df, e.get("left")), _operand(df, e.get("right"))
    if op in ("add", "+"):
        return left + right
    if op in ("sub", "-"):
        return left - right
    if op in ("mul", "*"):
        return left * right
    if op in ("div", "/"):
        return left / right.replace(0, np.nan) if isinstance(right, pd.Series) else (left / right if right else np.nan)
    if op == "concat":
        sep = e.get("sep", " ")
        ls = left.astype(str) if isinstance(left, pd.Series) else str(left)
        rs = right.astype(str) if isinstance(right, pd.Series) else str(right)
        return ls + sep + rs
    if op == "round":
        return left.round(int(e.get("digits", 2))) if isinstance(left, pd.Series) else round(left, 2)
    raise ValidationFailed(f"Unknown expression op '{op}'. Use add, sub, mul, div, concat, round.")


def _filter(df: pd.DataFrame, o: dict) -> pd.DataFrame:
    c = _col(df, o["column"])
    oper = _OPERATORS.get(o.get("operator", "eq"), o.get("operator", "eq"))
    v = o.get("value")
    s = df[c]
    if oper == "isnull":
        m = s.isna() | (s.astype(str).str.strip() == "")
    elif oper == "notnull":
        m = s.notna() & (s.astype(str).str.strip() != "")
    elif oper == "contains":
        m = s.astype(str).str.contains(str(v), case=False, na=False, regex=False)
    elif oper == "startswith":
        m = s.astype(str).str.lower().str.startswith(str(v).lower(), na=False)
    elif oper == "in":
        vals = v if isinstance(v, list) else [v]
        m = s.astype(str).str.lower().isin([str(x).lower() for x in vals])
    elif oper in ("eq", "ne"):
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            m = _num(s) == v
        else:
            m = s.astype(str).str.strip().str.lower() == str(v).strip().lower()
        m = ~m if oper == "ne" else m
    elif oper in ("gt", "gte", "lt", "lte"):
        try:
            num_v = float(v)
            left = _num(s)
        except (TypeError, ValueError):
            num_v = pd.to_datetime(v)
            left = pd.to_datetime(s, errors="coerce")
        m = {"gt": left > num_v, "gte": left >= num_v, "lt": left < num_v, "lte": left <= num_v}[oper]
    else:
        raise ValidationFailed(f"Unknown filter operator '{oper}'")
    return df[m.fillna(False)]


def apply_ops(df: pd.DataFrame, ops: list[dict], ctx: ToolContext | None = None) -> pd.DataFrame:
    for i, o in enumerate(ops or []):
        if not isinstance(o, dict) or "op" not in o:
            raise ValidationFailed(f"Operation #{i + 1} must be an object with an 'op' field")
        kind = o["op"]
        if kind == "filter":
            df = _filter(df, o)
        elif kind == "select":
            df = df[[_col(df, c) for c in o["columns"]]]
        elif kind == "drop_columns":
            df = df.drop(columns=[_col(df, c) for c in o["columns"]])
        elif kind == "rename":
            df = df.rename(columns={_col(df, k): v for k, v in o["mapping"].items()})
        elif kind == "dropna":
            cols = [_col(df, c) for c in o.get("columns", [])] or None
            df = df.dropna(subset=cols, how="any" if cols else "all")
        elif kind == "dedupe":
            cols = [_col(df, c) for c in o.get("columns", [])] or None
            df = df.drop_duplicates(subset=cols, keep=o.get("keep", "first"))
        elif kind == "trim":
            for c in df.columns:
                if pd.api.types.is_object_dtype(df[c]) or pd.api.types.is_string_dtype(df[c]):
                    df[c] = df[c].map(lambda x: re.sub(r"\s+", " ", x).strip() if isinstance(x, str) else x)
        elif kind == "fix_types":
            for c, t in o["columns"].items():
                cc = _col(df, c)
                if t == "number":
                    df[cc] = _num(df[cc])
                elif t == "date":
                    df[cc] = pd.to_datetime(df[cc], errors="coerce", dayfirst=bool(o.get("dayfirst", False)))
                elif t == "text":
                    df[cc] = df[cc].map(lambda x: None if pd.isna(x) else str(x))
        elif kind == "fill_na":
            cols = [_col(df, c) for c in o.get("columns", [])] or list(df.columns)
            df[cols] = df[cols].fillna(o.get("value", ""))
        elif kind == "replace":
            c = _col(df, o["column"])
            df[c] = df[c].replace(o["old"], o.get("new"))
        elif kind == "sort":
            by = o["by"] if isinstance(o["by"], list) else [o["by"]]
            df = df.sort_values([_col(df, c) for c in by], ascending=o.get("ascending", True), kind="stable")
        elif kind == "groupby":
            by = o["by"] if isinstance(o["by"], list) else [o["by"]]
            by = [_col(df, c) for c in by]
            agg = {}
            for c, f in o["agg"].items():
                cc = _col(df, c)
                if f in ("sum", "mean", "min", "max", "median"):
                    df[cc] = _num(df[cc])
                agg[cc] = f
            df = df.groupby(by, dropna=False, as_index=False).agg(agg)
        elif kind == "add_column":
            val = _expr(df, o["expr"]) if isinstance(o.get("expr"), dict) else o.get("value")
            df = df.copy()
            df[o["name"]] = val
        elif kind == "limit":
            df = df.head(int(o.get("n", 100)))
        elif kind == "merge":
            if ctx is None:
                raise ValidationFailed("merge needs a workspace context")
            other_path = ctx.path(o["other_path"], must_exist=True)
            other, _ = read_df(other_path, o.get("other_sheet"))
            on = o["on"] if isinstance(o["on"], list) else [o["on"]]
            df = df.merge(other, on=[_col(df, c) for c in on], how=o.get("how", "left"),
                          suffixes=("", f" ({other_path.stem})"))
        elif kind == "total_row":
            cols = [_col(df, c) for c in o.get("columns", [])] or [c for c in df.columns
                                                                     if pd.api.types.is_numeric_dtype(df[c])]
            total = {c: _num(df[c]).sum() for c in cols}
            first = df.columns[0]
            if first not in total:
                total[first] = o.get("label", "Total")
            df = pd.concat([df, pd.DataFrame([total])], ignore_index=True)
        else:
            raise ValidationFailed(
                f"Unknown op '{kind}'. Allowed: filter, select, drop_columns, rename, dropna, dedupe, trim, fix_types, "
                "fill_na, replace, sort, groupby, add_column, limit, merge, total_row")
    return df.reset_index(drop=True)


# ---------------------------------------------------------------------------
# writing
# ---------------------------------------------------------------------------
def _py(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float) and np.isnan(v):
        return None
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.to_pydatetime()
    if isinstance(v, np.generic):
        return v.item()
    if v is pd.NaT:
        return None
    return v


def _format_sheet(ws, df: pd.DataFrame, number_formats: dict[str, str] | None = None) -> None:
    for cell in ws[1]:
        cell.font = _xs.Font(bold=True)
        cell.fill = _header_fill()
        cell.alignment = _xs.Alignment(vertical="center")
    ws.freeze_panes = "A2"
    for idx, col in enumerate(df.columns, start=1):
        letter = _xu.get_column_letter(idx)
        fmt = (number_formats or {}).get(str(col))
        series = df[col]
        if not fmt:
            if pd.api.types.is_datetime64_any_dtype(series):
                fmt = "yyyy-mm-dd"
            elif pd.api.types.is_float_dtype(series):
                fmt = "#,##0.00"
            elif pd.api.types.is_integer_dtype(series):
                fmt = "#,##0" if series.abs().max() >= 10000 else "0"
        if fmt:
            for r in range(2, len(df) + 2):
                ws[f"{letter}{r}"].number_format = fmt
        sample = [str(col)] + [str(v) for v in series.head(200).tolist() if v is not None]
        width = min(max(len(s) for s in sample) + 2, 60)
        ws.column_dimensions[letter].width = max(width, 8)
    if len(df) > 0 and len(df.columns) > 0:
        ws.auto_filter.ref = ws.dimensions


def _unique_sheet(wb, name: str) -> str:
    base, n = name[:28], 1
    cand = name[:31]
    while cand in wb.sheetnames:
        n += 1
        cand = f"{base} ({n})"[:31]
    return cand


def write_df(path: Path, df: pd.DataFrame, sheet: str, if_exists: str, op, number_formats=None) -> str:
    """Write *df* into *path*/*sheet*; returns the sheet name actually used. Records backups on *op*."""
    sheet = (sheet or "Sheet1")[:31]
    if path.suffix.lower() in (".csv", ".tsv"):
        existed = path.exists()
        if existed:
            op.backup(path, "overwritten")
        df.to_csv(path, index=False, sep="\t" if path.suffix.lower() == ".tsv" else ",", encoding="utf-8-sig")
        if not existed:
            op.created(path)
        return path.stem
    if path.suffix.lower() != ".xlsx":
        raise ValidationFailed("Output must be a .xlsx or .csv file")
    existed = path.exists()
    if existed and if_exists != "replace":
        op.backup(path, "modified")
        wb = _xl.load_workbook(path)
        if sheet in wb.sheetnames:
            if if_exists == "replace_sheet":
                idx = wb.sheetnames.index(sheet)
                wb.remove(wb[sheet])
                ws = wb.create_sheet(sheet, idx)
            else:
                sheet = _unique_sheet(wb, sheet)
                ws = wb.create_sheet(sheet)
        else:
            ws = wb.create_sheet(sheet)
    else:
        if existed:
            op.backup(path, "overwritten")
        wb = _xl.Workbook()
        ws = wb.active
        ws.title = sheet
    ws.append([str(c) for c in df.columns])
    for row in df.itertuples(index=False):
        ws.append([_py(v) for v in row])
    _format_sheet(ws, df, number_formats)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    if not existed:
        op.created(path)
    return sheet


def _output_tier(ctx: ToolContext, output_path: str | None, sheet: str | None, if_exists: str) -> tuple[int, str]:
    if not output_path:
        return 1, "read"
    p = ctx.path(output_path)
    if not p.exists():
        return 2, "create"
    if if_exists == "replace" or p.suffix.lower() in (".csv", ".tsv"):
        return 3, "overwrite"
    if if_exists == "replace_sheet" and sheet and sheet in sheet_names(p):
        return 3, "overwrite"
    return 2, "edit"


def _describe_output(ctx: ToolContext, output_path: str, sheet: str | None, if_exists: str) -> dict:
    p = ctx.path(output_path)
    if if_exists == "replace" or p.suffix.lower() in (".csv", ".tsv"):
        title = f"Replace the whole file {p.name}"
    else:
        title = f"Replace sheet '{sheet}' in {p.name}"
    return {"title": title, "details": {"file": str(p), "sheet": sheet, "mode": if_exists,
                                        "existing_sheets": sheet_names(p) if p.exists() else []}}


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------
class InspectArgs(BaseModel):
    path: str = Field(..., description=".xlsx or .csv file")


@tool("excel_inspect", tier=1, risk="read", group="excel", summarize=lambda a: f"Inspect {Path(a.path).name}")
def excel_inspect(ctx: ToolContext, a: InspectArgs) -> ToolResult:
    """Show sheets, columns, data types, row counts and the first rows of an Excel/CSV file. Always do this before transforming."""
    p = ctx.path(a.path, must_exist=True)
    names = sheet_names(p)
    sheets = []
    has_formulas = False
    if p.suffix.lower() in EXCEL_EXT:
        wb = _xl.load_workbook(p, read_only=True)
        try:
            for ws in wb.worksheets[:10]:
                for row in ws.iter_rows(max_row=200):
                    if any(getattr(c, "data_type", None) == "f" for c in row):
                        has_formulas = True
                        break
        finally:
            wb.close()
    first_preview = None
    for name in names[:10]:
        df, _ = read_df(p, name)
        cols = [{"name": str(c), "type": str(df[c].dtype).replace("object", "text").replace("float64", "number")
                 .replace("int64", "integer").replace("datetime64[ns]", "date"),
                 "empty": int(df[c].isna().sum())} for c in df.columns]
        sheets.append({"sheet": name, "rows": len(df), "columns": cols,
                       "preview": [[_py(v) for v in r] for r in df.head(8).values.tolist()]})
        if first_preview is None:
            first_preview = df_preview(df, str(p), name, names)
    return ToolResult(True, f"{p.name}: {len(names)} sheet(s); first sheet has {sheets[0]['rows'] if sheets else 0} rows",
                      data={"file": str(p), "sheets": sheets, "has_formulas": has_formulas}, preview=first_preview)


class ReadRangeArgs(BaseModel):
    path: str
    sheet: Optional[str] = None
    range: Optional[str] = Field(None, description="e.g. A1:F50. Omit to read the table with headers.")
    max_rows: int = Field(100, ge=1, le=2000)


@tool("excel_read_range", tier=1, risk="read", group="excel", summarize=lambda a: f"Read {Path(a.path).name}")
def excel_read_range(ctx: ToolContext, a: ReadRangeArgs) -> ToolResult:
    """Read rows from a sheet (as a table with headers, or a raw cell range like A1:F50)."""
    p = ctx.path(a.path, must_exist=True)
    if a.range and p.suffix.lower() in EXCEL_EXT:
        wb = _xl.load_workbook(p, read_only=True, data_only=True)
        try:
            ws = wb[a.sheet] if a.sheet else wb.worksheets[0]
            rows = [[_py(v) for v in r] for r in ws[a.range]] if ":" in a.range else [[ws[a.range].value]]
            rows = [[c.value if hasattr(c, "value") else c for c in r] for r in rows]
        finally:
            wb.close()
        rows = rows[:a.max_rows]
        return ToolResult(True, f"Read {len(rows)} row(s) from {a.range}", data={"rows": rows},
                          preview=table_preview([_xu.get_column_letter(i + 1) for i in range(len(rows[0]) if rows else 0)],
                                                rows, str(p), a.sheet))
    df, name = read_df(p, a.sheet)
    shown = df.head(a.max_rows)
    return ToolResult(True, f"Read {len(shown)} of {len(df)} rows from {p.name} [{name}]",
                      data={"sheet": name, "columns": [str(c) for c in df.columns],
                            "rows": [[_py(v) for v in r] for r in shown.values.tolist()], "total_rows": len(df)},
                      preview=df_preview(df, str(p), name))


OPS_HELP = (
    "List of operations applied in order. Each is an object, e.g. "
    '{"op":"filter","column":"Status","operator":"eq|ne|gt|gte|lt|lte|contains|in|isnull|notnull","value":"Paid"}, '
    '{"op":"select","columns":["A","B"]}, {"op":"rename","mapping":{"old":"new"}}, {"op":"dropna","columns":["Amount"]}, '
    '{"op":"dedupe","columns":["Invoice"]}, {"op":"trim"}, {"op":"fix_types","columns":{"Amount":"number","Date":"date"}}, '
    '{"op":"fill_na","columns":["X"],"value":0}, {"op":"sort","by":["Date"],"ascending":true}, '
    '{"op":"groupby","by":["Vendor"],"agg":{"Amount":"sum"}}, '
    '{"op":"add_column","name":"Net","expr":{"op":"sub","left":"Amount","right":"Tax"}}, '
    '{"op":"merge","other_path":"other.xlsx","on":["ID"],"how":"left"}, {"op":"total_row"}, {"op":"limit","n":10}'
)


class TransformArgs(BaseModel):
    path: str = Field(..., description="Source .xlsx/.csv")
    sheet: Optional[str] = None
    ops: list[dict[str, Any]] = Field(default_factory=list, description=OPS_HELP)
    output_path: Optional[str] = Field(None, description="Where to save the result (.xlsx/.csv). Omit to only preview the result.")
    output_sheet: str = "Result"
    if_exists: Literal["new_sheet", "replace_sheet", "replace"] = Field(
        "new_sheet", description="If output file exists: add a new sheet (default), replace that sheet, or replace the whole file")


@tool("excel_transform", tier=2, risk="create", group="excel",
      classify=lambda c, a: _output_tier(c, a.output_path, a.output_sheet, a.if_exists),
      describe=lambda c, a: _describe_output(c, a.output_path, a.output_sheet, a.if_exists),
      summarize=lambda a: f"Transform {Path(a.path).name}" + (f" → {Path(a.output_path).name}" if a.output_path else " (preview)"))
def excel_transform(ctx: ToolContext, a: TransformArgs) -> ToolResult:
    """Clean/filter/aggregate a sheet with safe operations, and optionally save the result as a formatted sheet or file. Prefer saving to a NEW file (e.g. name_cleaned.xlsx)."""
    p = ctx.path(a.path, must_exist=True)
    df, name = read_df(p, a.sheet)
    before = len(df)
    out = apply_ops(df, a.ops, ctx)
    if not a.output_path:
        return ToolResult(True, f"Result: {len(out)} rows (from {before}); not saved",
                          data={"columns": [str(c) for c in out.columns],
                                "rows": [[_py(v) for v in r] for r in out.head(50).values.tolist()],
                                "total_rows": len(out)}, preview=df_preview(out, None, "Result"))
    dest = ctx.path(a.output_path, for_write=True)
    tier, _ = _output_tier(ctx, a.output_path, a.output_sheet, a.if_exists)
    op = ctx.begin_op("excel_transform", tier, a.model_dump())
    used = write_df(dest, out, a.output_sheet, a.if_exists, op)
    return ToolResult(True, f"Saved {len(out)} rows to {dest.name} [{used}]",
                      data={"path": str(dest), "sheet": used, "rows": len(out), "columns": [str(c) for c in out.columns]},
                      preview=df_preview(out, str(dest), used), outputs=[str(dest)],
                      op_id=op.commit(f"Wrote {len(out)} rows to {dest.name} [{used}]"))


class WriteTableArgs(BaseModel):
    path: str = Field(..., description="Target .xlsx (or .csv)")
    sheet: str = "Sheet1"
    columns: list[str]
    rows: list[list[Any]]
    if_exists: Literal["new_sheet", "replace_sheet", "replace"] = "new_sheet"
    number_formats: Optional[dict[str, str]] = Field(None, description="e.g. {'Amount': '#,##0.00'}")


@tool("excel_write_table", tier=2, risk="create", group="excel",
      classify=lambda c, a: _output_tier(c, a.path, a.sheet, a.if_exists),
      describe=lambda c, a: _describe_output(c, a.path, a.sheet, a.if_exists),
      summarize=lambda a: f"Write table to {Path(a.path).name}")
def excel_write_table(ctx: ToolContext, a: WriteTableArgs) -> ToolResult:
    """Write a table (header + rows) to a formatted Excel sheet. Creates the file if needed."""
    dest = ctx.path(a.path, for_write=True)
    width = len(a.columns)
    rows = [list(r)[:width] + [None] * (width - len(r)) for r in a.rows]
    df = pd.DataFrame(rows, columns=_dedupe(a.columns))
    for c in df.columns:
        conv = _num(df[c])
        if conv.notna().sum() == df[c].notna().sum() and df[c].notna().any():
            df[c] = conv
    tier, _ = _output_tier(ctx, a.path, a.sheet, a.if_exists)
    op = ctx.begin_op("excel_write_table", tier, {"path": str(dest), "sheet": a.sheet, "rows": len(rows)})
    used = write_df(dest, df, a.sheet, a.if_exists, op, a.number_formats)
    return ToolResult(True, f"Wrote {len(df)} rows to {dest.name} [{used}]", data={"path": str(dest), "sheet": used},
                      preview=df_preview(df, str(dest), used), outputs=[str(dest)],
                      op_id=op.commit(f"Wrote table ({len(df)} rows) to {dest.name} [{used}]"))


class CellUpdate(BaseModel):
    cell: str = Field(..., description="e.g. B4")
    value: Any = Field(None, description="Number, text, or a formula starting with '='")


class UpdateCellsArgs(BaseModel):
    path: str
    sheet: Optional[str] = None
    updates: list[CellUpdate]
    allow_formula_overwrite: bool = False


@tool("excel_update_cells", tier=2, risk="edit", group="excel",
      classify=lambda c, a: (3, "overwrite") if a.allow_formula_overwrite else (2, "edit"),
      summarize=lambda a: f"Update {len(a.updates)} cell(s) in {Path(a.path).name}")
def excel_update_cells(ctx: ToolContext, a: UpdateCellsArgs) -> ToolResult:
    """Edit specific cells in place (keeps all other sheets, formulas and formatting). Existing formula cells are protected."""
    p = ctx.path(a.path, must_exist=True, for_write=True)
    if p.suffix.lower() != ".xlsx":
        return ToolResult(False, "Only .xlsx files can be edited in place")
    wb = _xl.load_workbook(p)
    ws = wb[a.sheet] if a.sheet else wb.worksheets[0]
    skipped, changed = [], []
    for u in a.updates:
        if not re.fullmatch(r"[A-Za-z]{1,3}\d{1,7}", u.cell.strip()):
            skipped.append(f"{u.cell} (invalid cell reference)")
            continue
        cell = ws[u.cell.strip().upper()]
        if cell.data_type == "f" and not a.allow_formula_overwrite:
            skipped.append(f"{u.cell} (contains formula {cell.value})")
            continue
        changed.append({"cell": u.cell.upper(), "old": _py(cell.value) if not isinstance(cell.value, datetime) else
                        cell.value.isoformat(), "new": u.value})
        cell.value = u.value
    if not changed:
        return ToolResult(False, "No cells changed: " + "; ".join(skipped))
    op = ctx.begin_op("excel_update_cells", 3 if a.allow_formula_overwrite else 2, a.model_dump())
    op.backup(p, "modified")
    wb.save(p)
    msg = f"Updated {len(changed)} cell(s) in {p.name} [{ws.title}]" + (f"; skipped {len(skipped)}" if skipped else "")
    return ToolResult(True, msg, data={"changed": changed, "skipped": skipped}, outputs=[str(p)],
                      preview=table_preview(["Cell", "Old", "New"], [[c["cell"], c["old"], c["new"]] for c in changed],
                                            str(p), ws.title), op_id=op.commit(msg))


class MergeFilesArgs(BaseModel):
    paths: list[str] = Field(..., min_length=1)
    sheet: Optional[str] = Field(None, description="Sheet to read from each file (default: first)")
    output_path: str
    add_source_column: bool = True


@tool("excel_merge_files", tier=2, risk="create", group="excel",
      classify=lambda c, a: _output_tier(c, a.output_path, None, "replace"),
      describe=lambda c, a: _describe_output(c, a.output_path, None, "replace"),
      summarize=lambda a: f"Combine {len(a.paths)} files → {Path(a.output_path).name}")
def excel_merge_files(ctx: ToolContext, a: MergeFilesArgs) -> ToolResult:
    """Stack the rows of several Excel/CSV files with similar columns into one new file."""
    frames = []
    for raw in a.paths:
        ctx.check_cancel()
        p = ctx.path(raw, must_exist=True)
        df, _ = read_df(p, a.sheet)
        if a.add_source_column:
            df.insert(0, "Source file", p.name)
        frames.append(df)
    out = pd.concat(frames, ignore_index=True, sort=False)
    dest = ctx.path(a.output_path, for_write=True)
    op = ctx.begin_op("excel_merge_files", 3 if dest.exists() else 2, a.model_dump())
    used = write_df(dest, out, "Combined", "replace", op)
    return ToolResult(True, f"Combined {len(frames)} files ({len(out)} rows) into {dest.name}",
                      data={"path": str(dest), "rows": len(out), "columns": [str(c) for c in out.columns]},
                      preview=df_preview(out, str(dest), used), outputs=[str(dest)],
                      op_id=op.commit(f"Combined {len(frames)} files into {dest.name}"))
