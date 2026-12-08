"""Preview payloads for the right pane (SPEC §4.8)."""
from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

MAX_ROWS = 200
MAX_TEXT = 50_000
MAX_THUMBS = 5
TEXT_EXT = {".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".html", ".htm", ".log", ".ini", ".yaml", ".yml",
            ".py", ".js", ".ts", ".sql"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp"}


def _cell(v: Any) -> Any:
    if v is None:
        return None
    try:
        import math

        if isinstance(v, float) and math.isnan(v):
            return None
    except Exception:
        pass
    if hasattr(v, "isoformat"):
        try:
            return v.isoformat()
        except Exception:
            return str(v)
    if isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


def table_preview(columns: list, rows: list[list], path: str | None = None, sheet: str | None = None,
                  sheets: list[str] | None = None, total_rows: int | None = None) -> dict:
    total = total_rows if total_rows is not None else len(rows)
    return {"kind": "table", "path": path, "sheets": sheets or ([sheet] if sheet else []), "sheet": sheet,
            "columns": [str(c) for c in columns], "rows": [[_cell(v) for v in r] for r in rows[:MAX_ROWS]],
            "total_rows": total, "truncated": total > MAX_ROWS}


def df_preview(df, path: str | None = None, sheet: str | None = None, sheets: list[str] | None = None) -> dict:
    return table_preview(list(df.columns), df.head(MAX_ROWS).values.tolist(), path, sheet, sheets, len(df))


def text_preview(text: str, path: str | None = None, source: str = "digital", pages: int | None = None) -> dict:
    return {"kind": "text", "path": path, "text": text[:MAX_TEXT], "source": source, "pages": pages,
            "truncated": len(text) > MAX_TEXT}


def image_data_url(path: Path, max_side: int = 1200) -> str:
    from PIL import Image

    with Image.open(path) as im:
        im.seek(0)
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        im.save(buf, "PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def pdf_thumbnails(path: Path, n: int = 3, dpi: int = 60) -> tuple[int, list[str]]:
    import pymupdf

    with pymupdf.open(path) as doc:
        thumbs = []
        for i in range(min(n, doc.page_count)):
            pix = doc[i].get_pixmap(dpi=dpi)
            thumbs.append("data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode())
        return doc.page_count, thumbs


def build_preview(path: Path | str | None, sheet: str | None = None) -> dict | None:
    if path is None:
        return None
    path = Path(path)
    if not path.exists():
        return None
    if path.is_dir():
        items = sorted(path.iterdir())[:MAX_ROWS]
        rows = [[p.name, "folder" if p.is_dir() else "file", p.stat().st_size if p.is_file() else None]
                for p in items if not p.name.startswith(".")]
        return table_preview(["Name", "Type", "Size"], rows, str(path))
    ext = path.suffix.lower()
    try:
        if ext in (".xlsx", ".xlsm"):
            from tools.excel import read_df, sheet_names

            names = sheet_names(path)
            sh = sheet if sheet in names else names[0]
            df, _ = read_df(path, sh)
            return df_preview(df, str(path), sh, names)
        if ext in (".csv", ".tsv"):
            from tools.excel import read_df

            df, _ = read_df(path)
            return df_preview(df, str(path))
        if ext == ".pdf":
            import pymupdf

            pages, thumbs = pdf_thumbnails(path)
            with pymupdf.open(path) as doc:
                text = "\n\n".join(doc[i].get_text() for i in range(min(5, doc.page_count)))
            out = {"kind": "pdf", "path": str(path), "pages": pages, "thumbnails": thumbs[:MAX_THUMBS],
                   "text": text[:MAX_TEXT]}
            return out
        if ext in IMAGE_EXT:
            return {"kind": "image", "path": str(path), "data_url": image_data_url(path)}
        if ext in (".docx", ".dotx", ".docm"):
            from tools.word import docx_preview

            return docx_preview(path)
        if ext in (".pptx", ".potx", ".pptm"):
            from tools.ppt import pptx_preview

            return pptx_preview(path)
        if ext == ".zip":
            import zipfile

            with zipfile.ZipFile(path) as zf:
                infos = [i for i in zf.infolist() if not i.is_dir()][:500]
            return table_preview(["file", "bytes"], [[i.filename, i.file_size] for i in infos], str(path))
        if ext in TEXT_EXT or path.stat().st_size < 200_000 and _looks_text(path):
            return text_preview(path.read_text(encoding="utf-8", errors="replace"), str(path))
    except Exception as e:
        return {"kind": "binary", "path": str(path), "size_bytes": path.stat().st_size, "error": str(e)}
    return {"kind": "binary", "path": str(path), "size_bytes": path.stat().st_size}


def _looks_text(path: Path) -> bool:
    try:
        chunk = path.read_bytes()[:4096]
    except OSError:
        return False
    return b"\x00" not in chunk
