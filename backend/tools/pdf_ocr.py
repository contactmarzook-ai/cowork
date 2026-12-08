"""PDF & offline OCR engine (SPEC §6.4).

Digital text comes from PyMuPDF; tables from pdfplumber. Pages with (almost) no text layer
are rendered at 200–300 DPI and OCR'd with RapidOCR (ONNX models bundled in the wheel).
"""
from __future__ import annotations

import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Literal, Optional

import numpy as np
import pymupdf
from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

from core import lowram
from core.errors import ValidationFailed
from tools.base import ToolContext, ToolResult, tool
from tools.preview import pdf_thumbnails, table_preview, text_preview

log = logging.getLogger(__name__)

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}

# ---------------------------------------------------------------------------
# OCR engine
# ---------------------------------------------------------------------------
_ocr_lock = threading.Lock()
_ocr_engine = None


def get_ocr():
    global _ocr_engine
    with _ocr_lock:
        if _ocr_engine is None:
            from rapidocr_onnxruntime import RapidOCR

            _ocr_engine = RapidOCR()
        lowram.touch("ocr")
        return _ocr_engine


def release_ocr() -> bool:
    """Drop the OCR engine (SPEC §27.3); it loads again on the next OCR call."""
    global _ocr_engine
    with _ocr_lock:
        had, _ocr_engine = _ocr_engine is not None, None
    return had


lowram.register("ocr", release_ocr)


def ocr_array(img: np.ndarray) -> list[tuple[list, str, float]]:
    engine = get_ocr()
    with _ocr_lock:  # onnxruntime session is thread-safe, but keep memory predictable
        result, _ = engine(img)
    return [(r[0], r[1], float(r[2])) for r in (result or [])]


def group_lines(items: list[tuple[list, str, float]]) -> list[list[tuple[float, float, str]]]:
    """Group OCR boxes into text lines: returns [[(x_left, x_right, text), ...], ...] top-to-bottom."""
    boxes = []
    for box, text, _score in items:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        boxes.append((min(ys), max(ys), min(xs), max(xs), text))
    boxes.sort(key=lambda b: ((b[0] + b[1]) / 2, b[2]))
    lines: list[list] = []
    cur: list = []
    cur_mid = cur_h = None
    for b in boxes:
        mid, h = (b[0] + b[1]) / 2, b[1] - b[0]
        if cur and abs(mid - cur_mid) <= max(cur_h, h) * 0.6:
            cur.append(b)
            cur_mid = (cur_mid * (len(cur) - 1) + mid) / len(cur)
        else:
            if cur:
                lines.append(cur)
            cur, cur_mid, cur_h = [b], mid, h
    if cur:
        lines.append(cur)
    return [[(b[2], b[3], b[4]) for b in sorted(line, key=lambda b: b[2])] for line in lines]


def lines_to_text(lines: list[list[tuple[float, float, str]]]) -> str:
    out = []
    for line in lines:
        parts = []
        prev_right = None
        for left, right, text in line:
            if prev_right is not None and left - prev_right > 40:
                parts.append("\t")
            elif parts:
                parts.append(" ")
            parts.append(text)
            prev_right = right
        out.append("".join(parts))
    return "\n".join(out)


def ocr_pixmap(pix: pymupdf.Pixmap) -> list[tuple[list, str, float]]:
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 1:
        img = np.stack([img[:, :, 0]] * 3, axis=-1)
    return ocr_array(np.ascontiguousarray(img[:, :, :3]))


def ocr_image_file(path: Path) -> list[list[tuple[list, str, float]]]:
    """OCR every frame of an image file (multi-page TIFF supported)."""
    from PIL import Image, ImageSequence

    pages = []
    with Image.open(path) as im:
        for frame in ImageSequence.Iterator(im):
            rgb = frame.convert("RGB")
            # upscale small images — OCR accuracy drops below ~1000px wide
            if rgb.width < 1000:
                f = 1000 / rgb.width
                rgb = rgb.resize((int(rgb.width * f), int(rgb.height * f)))
            pages.append(ocr_array(np.asarray(rgb)))
    return pages


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def parse_pages(spec: str | None, count: int) -> list[int]:
    """'1-3,5,8-' -> zero-based page indexes."""
    if not spec or spec.strip().lower() in ("all", "*"):
        return list(range(count))
    out: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d*)\s*-\s*(\d*)", part)
        if m:
            a = int(m.group(1) or 1)
            b = int(m.group(2) or count)
        elif part.isdigit():
            a = b = int(part)
        else:
            raise ValidationFailed(f"Bad page range '{part}' (use e.g. 1-3,5,8-)")
        out += [i - 1 for i in range(max(a, 1), min(b, count) + 1) if i - 1 not in out]
    return out


def page_needs_ocr(page: pymupdf.Page, min_chars: int) -> bool:
    text = page.get_text()
    return len(re.sub(r"\s", "", text)) < min_chars


def _ocr_settings(ctx: ToolContext) -> tuple[int, int]:
    dpi = int(ctx.settings.get("ocr.dpi", 250) or 250)
    return max(200, min(300, dpi)), int(ctx.settings.get("ocr.min_chars_per_page", 25) or 25)


def extract_pdf_pages(ctx: ToolContext, path: Path, pages: list[int], ocr: str) -> list[dict]:
    dpi, min_chars = _ocr_settings(ctx)
    out = []
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            raise ValidationFailed(f"{path.name} is password-protected")
        for n, i in enumerate(pages):
            ctx.check_cancel()
            page = doc[i]
            text = page.get_text()
            source = "digital"
            if ocr == "force" or (ocr == "auto" and page_needs_ocr(page, min_chars)):
                ctx.progress(f"OCR page {i + 1} of {doc.page_count}", (n + 1) / len(pages))
                items = ocr_pixmap(page.get_pixmap(dpi=dpi))
                ocr_text = lines_to_text(group_lines(items))
                if ocr == "force" or len(ocr_text.strip()) > len(text.strip()):
                    text, source = ocr_text, "ocr"
            out.append({"page": i + 1, "source": source, "text": text.strip()})
    return out


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------
class ExtractTextArgs(BaseModel):
    path: str = Field(..., description="PDF or image (.png/.jpg/.jpeg/.tif/.tiff)")
    pages: Optional[str] = Field(None, description="Page range like '1-3,5'. Default: all pages")
    ocr: Literal["auto", "force", "off"] = Field("auto", description="auto = OCR only scanned pages")
    max_chars: int = Field(15000, ge=500, le=200000)


@tool("pdf_extract_text", tier=1, risk="read", group="pdf",
      summarize=lambda a: f"Extract text from {Path(a.path).name}")
def pdf_extract_text(ctx: ToolContext, a: ExtractTextArgs) -> ToolResult:
    """Extract text from a PDF or an image. Scanned pages/images are OCR'd offline automatically. Returns text per page."""
    p = ctx.path(a.path, must_exist=True)
    ext = p.suffix.lower()
    if ext in IMAGE_EXT:
        if a.ocr == "off":
            return ToolResult(False, "Images need OCR; use ocr='auto'")
        ctx.progress(f"OCR {p.name}", None)
        frames = ocr_image_file(p)
        pages = [{"page": i + 1, "source": "ocr", "text": lines_to_text(group_lines(items))}
                 for i, items in enumerate(frames)]
        total_pages = len(frames)
    elif ext == ".pdf":
        with pymupdf.open(p) as doc:
            total_pages = doc.page_count
        idx = parse_pages(a.pages, total_pages)
        pages = extract_pdf_pages(ctx, p, idx, a.ocr)
    else:
        return ToolResult(False, f"{p.name} is not a PDF or image")
    full = "\n\n".join(f"--- Page {pg['page']} ({pg['source']}) ---\n{pg['text']}" for pg in pages)
    sources = {pg["source"] for pg in pages}
    src = sources.pop() if len(sources) == 1 else "mixed"
    ocr_pages = [pg["page"] for pg in pages if pg["source"] == "ocr"]
    trunc = len(full) > a.max_chars
    summary = f"Extracted {len(full):,} chars from {len(pages)} page(s) of {p.name}"
    if ocr_pages:
        summary += f" (OCR on {len(ocr_pages)} page(s))"
    return ToolResult(True, summary, data={"path": str(p), "total_pages": total_pages, "ocr_pages": ocr_pages,
                                           "text": full[:a.max_chars], "truncated": trunc},
                      preview=text_preview(full, str(p), src, total_pages))


class ExtractTablesArgs(BaseModel):
    path: str
    pages: Optional[str] = None
    max_tables: int = Field(20, ge=1, le=100)


def _ocr_table(items) -> list[list[str]]:
    """Best-effort table from OCR boxes: lines → rows, large horizontal gaps → cells."""
    rows = []
    for line in group_lines(items):
        cells, prev_right = [], None
        for left, right, text in line:
            if prev_right is not None and left - prev_right < 25 and cells:
                cells[-1] += " " + text
            else:
                cells.append(text)
            prev_right = right
        rows.append(cells)
    return rows


@tool("pdf_extract_tables", tier=1, risk="read", group="pdf",
      summarize=lambda a: f"Extract tables from {Path(a.path).name}")
def pdf_extract_tables(ctx: ToolContext, a: ExtractTablesArgs) -> ToolResult:
    """Extract tables from a PDF (digital tables precisely; scanned pages best-effort via OCR) or an image."""
    p = ctx.path(a.path, must_exist=True)
    tables: list[dict] = []
    if p.suffix.lower() in IMAGE_EXT:
        for i, items in enumerate(ocr_image_file(p)):
            rows = _ocr_table(items)
            if rows:
                tables.append({"page": i + 1, "source": "ocr", "rows": rows})
    else:
        import pdfplumber

        dpi, min_chars = _ocr_settings(ctx)
        with pdfplumber.open(p) as pdf, pymupdf.open(p) as doc:
            for i in parse_pages(a.pages, len(pdf.pages)):
                ctx.check_cancel()
                if page_needs_ocr(doc[i], min_chars):
                    ctx.progress(f"OCR page {i + 1}", None)
                    rows = _ocr_table(ocr_pixmap(doc[i].get_pixmap(dpi=dpi)))
                    if rows:
                        tables.append({"page": i + 1, "source": "ocr", "rows": rows})
                else:
                    for t in pdf.pages[i].extract_tables():
                        rows = [[(c or "").strip() for c in r] for r in t if any(c for c in r)]
                        if rows:
                            tables.append({"page": i + 1, "source": "digital", "rows": rows})
                if len(tables) >= a.max_tables:
                    break
    tables = tables[:a.max_tables]
    prev = None
    if tables:
        t0 = tables[0]["rows"]
        width = max(len(r) for r in t0)
        hdr = t0[0] + [""] * (width - len(t0[0]))
        prev = table_preview(hdr, [r + [""] * (width - len(r)) for r in t0[1:]], str(p))
    for t in tables:  # header/rows split for the model
        t["columns"], t["rows"] = t["rows"][0], t["rows"][1:60]
    return ToolResult(True, f"Found {len(tables)} table(s) in {p.name}", data={"tables": tables}, preview=prev)


class MergeArgs(BaseModel):
    paths: list[str] = Field(..., min_length=2, description="PDFs and/or images, in order")
    output_path: str


def _new_output_tier(ctx: ToolContext, path: str) -> tuple[int, str]:
    return (3, "overwrite") if ctx.path(path).exists() else (2, "create")


def _write_pdf(ctx: ToolContext, op, dest: Path, doc: pymupdf.Document) -> None:
    existed = dest.exists()
    if existed:
        op.backup(dest, "overwritten")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    doc.save(tmp, garbage=3, deflate=True)
    os.replace(tmp, dest)
    if not existed:
        op.created(dest)


@tool("pdf_merge", tier=2, risk="create", group="pdf", classify=lambda c, a: _new_output_tier(c, a.output_path),
      summarize=lambda a: f"Merge {len(a.paths)} files → {Path(a.output_path).name}")
def pdf_merge(ctx: ToolContext, a: MergeArgs) -> ToolResult:
    """Combine several PDFs and/or images into one PDF."""
    dest = ctx.path(a.output_path, for_write=True)
    if dest.suffix.lower() != ".pdf":
        return ToolResult(False, "output_path must end with .pdf")
    out = pymupdf.open()
    for raw in a.paths:
        src = ctx.path(raw, must_exist=True)
        if src.suffix.lower() in IMAGE_EXT:
            with pymupdf.open(src) as img:
                out.insert_pdf(pymupdf.open("pdf", img.convert_to_pdf()))
        else:
            with pymupdf.open(src) as d:
                out.insert_pdf(d)
    op = ctx.begin_op("pdf_merge", 3 if dest.exists() else 2, a.model_dump())
    pages = out.page_count
    _write_pdf(ctx, op, dest, out)
    out.close()
    n, thumbs = pdf_thumbnails(dest)
    return ToolResult(True, f"Merged {len(a.paths)} files into {dest.name} ({pages} pages)", data={"path": str(dest)},
                      outputs=[str(dest)], preview={"kind": "pdf", "path": str(dest), "pages": n, "thumbnails": thumbs},
                      op_id=op.commit(f"Merged {len(a.paths)} files into {dest.name}"))


class SplitArgs(BaseModel):
    path: str
    ranges: list[str] = Field(..., description="e.g. ['1-3','4-'] — one output file per range")
    output_dir: Optional[str] = Field(None, description="Default: same folder as the PDF")


def _split_targets(ctx: ToolContext, a: SplitArgs) -> list[Path]:
    src = ctx.path(a.path, must_exist=True)
    out_dir = ctx.path(a.output_dir, for_write=True) if a.output_dir else src.parent
    return [out_dir / f"{src.stem}_p{r.replace(' ', '')}.pdf" for r in a.ranges]


@tool("pdf_split", tier=2, risk="create", group="pdf",
      classify=lambda c, a: (3, "overwrite") if any(t.exists() for t in _split_targets(c, a)) else (2, "create"),
      summarize=lambda a: f"Split {Path(a.path).name} into {len(a.ranges)} file(s)")
def pdf_split(ctx: ToolContext, a: SplitArgs) -> ToolResult:
    """Split a PDF into several files by page ranges."""
    src = ctx.path(a.path, must_exist=True)
    targets = _split_targets(ctx, a)
    op = ctx.begin_op("pdf_split", 2, a.model_dump())
    outs = []
    with pymupdf.open(src) as doc:
        for r, dest in zip(a.ranges, targets):
            idx = parse_pages(r, doc.page_count)
            if not idx:
                continue
            part = pymupdf.open()
            for i in idx:
                part.insert_pdf(doc, from_page=i, to_page=i)
            _write_pdf(ctx, op, dest, part)
            part.close()
            outs.append(str(dest))
    return ToolResult(True, f"Created {len(outs)} PDF(s) from {src.name}", data={"files": outs}, outputs=outs,
                      op_id=op.commit(f"Split {src.name} into {len(outs)} files"))


# ---------------------------------------------------------------------------
# report generation (reportlab)
# ---------------------------------------------------------------------------
_FONT_CACHE: dict[str, str] = {}


def _fonts() -> tuple[str, str]:
    if _FONT_CACHE:
        return _FONT_CACHE["regular"], _FONT_CACHE["bold"]
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    cands = [(win_fonts / "segoeui.ttf", win_fonts / "segoeuib.ttf"), (win_fonts / "arial.ttf", win_fonts / "arialbd.ttf"),
             (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
              Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"))]
    for reg, bold in cands:
        if reg.exists() and bold.exists():
            try:
                pdfmetrics.registerFont(TTFont("CwRegular", str(reg)))
                pdfmetrics.registerFont(TTFont("CwBold", str(bold)))
                _FONT_CACHE.update(regular="CwRegular", bold="CwBold")
                return "CwRegular", "CwBold"
            except Exception:
                continue
    _FONT_CACHE.update(regular="Helvetica", bold="Helvetica-Bold")
    return "Helvetica", "Helvetica-Bold"


def _esc(s: Any) -> str:
    s = "" if s is None else str(s)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)


def markdown_to_blocks(text: str) -> list[dict]:
    blocks: list[dict] = []
    para: list[str] = []
    table: list[list[str]] = []
    bullets: list[str] = []

    def flush():
        nonlocal para, table, bullets
        if para:
            blocks.append({"type": "paragraph", "text": " ".join(para)})
        if bullets:
            blocks.append({"type": "bullets", "items": bullets})
        if table:
            blocks.append({"type": "table", "columns": table[0], "rows": table[1:]})
        para, table, bullets = [], [], []

    for line in text.splitlines():
        s = line.strip()
        if not s:
            flush()
            continue
        if s.startswith("|"):
            if para or bullets:
                flush()
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            table.append(cells)
            continue
        if table:
            flush()
        m = re.match(r"^(#{1,3})\s+(.*)", s)
        if m:
            flush()
            blocks.append({"type": "heading", "text": m.group(2), "level": len(m.group(1))})
        elif re.match(r"^([-*•]|\d+[.)])\s+", s):
            if para:
                blocks.append({"type": "paragraph", "text": " ".join(para)})
                para = []
            bullets.append(re.sub(r"^([-*•]|\d+[.)])\s+", "", s))
        else:
            if bullets:
                flush()
            para.append(s)
    flush()
    return blocks


class ReportArgs(BaseModel):
    output_path: str = Field(..., description="Target .pdf")
    title: str
    content: Optional[str] = Field(None, description="Report body in simple Markdown: # headings, paragraphs, - bullets, | tables |")
    blocks: Optional[list[dict[str, Any]]] = Field(
        None, description="Alternative to content: [{type:'heading'|'paragraph'|'bullets'|'table'|'image', text, items, columns, rows, path}]")
    page_size: Literal["A4", "Letter"] = "A4"
    logo_path: Optional[str] = Field(None, description="One-off logo image")
    use_brand_kit: SkipJsonSchema[bool] = True  # Brand Kit defaults (SPEC §21.3); not shown to the model


@tool("pdf_create_report", tier=2, risk="create", group="pdf", classify=lambda c, a: _new_output_tier(c, a.output_path),
      summarize=lambda a: f"Create report {Path(a.output_path).name}")
def pdf_create_report(ctx: ToolContext, a: ReportArgs) -> ToolResult:
    """Generate a clean, formatted PDF report (title, headings, paragraphs, bullet lists, tables, images)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (Image, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer, Table,
                                    TableStyle)

    dest = ctx.path(a.output_path, for_write=True)
    if dest.suffix.lower() != ".pdf":
        return ToolResult(False, "output_path must end with .pdf")
    blocks = a.blocks or markdown_to_blocks(a.content or "")
    reg, bold = _fonts()
    ss = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=ss["BodyText"], fontName=reg, fontSize=10, leading=14)
    cell = ParagraphStyle("cell", parent=body, fontSize=8.5, leading=11)
    hdr_cell = ParagraphStyle("hcell", parent=cell, fontName=bold)
    h = {1: ParagraphStyle("h1", parent=ss["Heading1"], fontName=bold, fontSize=15, spaceBefore=10),
         2: ParagraphStyle("h2", parent=ss["Heading2"], fontName=bold, fontSize=12.5, spaceBefore=8),
         3: ParagraphStyle("h3", parent=ss["Heading3"], fontName=bold, fontSize=11, spaceBefore=6)}
    title_style = ParagraphStyle("title", parent=ss["Title"], fontName=bold, fontSize=20, spaceAfter=6)
    pagesize = A4 if a.page_size == "A4" else letter
    width = pagesize[0] - 36 * mm
    story: list = [Paragraph(_esc(a.title), title_style)]
    from datetime import datetime

    story += [Paragraph(datetime.now().strftime("%d %B %Y"), ParagraphStyle("date", parent=body, textColor=colors.grey)),
              Spacer(1, 8)]
    for b in blocks:
        t = b.get("type")
        if t == "heading":
            story.append(Paragraph(_esc(b.get("text")), h.get(int(b.get("level", 2)), h[2])))
        elif t == "paragraph":
            story.append(Paragraph(_esc(b.get("text")), body))
            story.append(Spacer(1, 4))
        elif t == "bullets":
            items = [ListItem(Paragraph(_esc(i), body), leftIndent=12) for i in b.get("items", [])]
            story.append(ListFlowable(items, bulletType="bullet", start="•", leftIndent=12))
        elif t == "table":
            cols = [str(c) for c in b.get("columns", [])]
            rows = b.get("rows", [])
            ncols = max([len(cols)] + [len(r) for r in rows]) if (cols or rows) else 0
            if not ncols:
                continue
            data = []
            if cols:
                data.append([Paragraph(_esc(c), hdr_cell) for c in cols + [""] * (ncols - len(cols))])
            for r in rows[:500]:
                r = list(r) + [""] * (ncols - len(r))
                data.append([Paragraph(_esc(f"{v:,.2f}" if isinstance(v, float) else v), cell) for v in r])
            tbl = Table(data, colWidths=[width / ncols] * ncols, repeatRows=1 if cols else 0)
            style = [("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#B8C4D6")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                     ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F7FB")])]
            if cols:
                style.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DCE6F1")))
            tbl.setStyle(TableStyle(style))
            story += [tbl, Spacer(1, 8)]
        elif t == "image":
            ip = ctx.path(b.get("path", ""), must_exist=True)
            from PIL import Image as PILImage

            with PILImage.open(ip) as im:
                w, hgt = im.size
            scale = min(width / w, (pagesize[1] * 0.5) / hgt, 1.0)
            story.append(Image(str(ip), width=w * scale, height=hgt * scale))
        elif b.get("text"):
            story.append(Paragraph(_esc(b["text"]), body))

    # logo: a one-off logo_path, else the Brand Kit logo (top-right of page 1)
    logo, brand_note, brand_used = None, None, []
    if a.logo_path:
        logo = ctx.path(a.logo_path, must_exist=True)
        if logo.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            return ToolResult(False, "logo_path must be a .png or .jpg image")
    elif a.use_brand_kit:
        from core import brand

        logo, brand_note = brand.file_for(ctx.settings, "logo_path")
        if logo is not None:
            brand_used.append("logo")
    logo_size = None
    if logo is not None:
        try:
            from PIL import Image as PILImage

            with PILImage.open(logo) as im:
                lw, lh = im.size
            sc = min(40 * mm / lw, 18 * mm / lh)
            logo_size = (lw * sc, lh * sc)
        except Exception as e:  # a broken logo must not break the report
            brand_note, logo, brand_used = f"Logo could not be read ({e.__class__.__name__}) — skipped", None, []
    if logo is not None:
        story.insert(0, Spacer(1, 12 * mm))  # keep the title clear of the logo

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont(reg, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawRightString(pagesize[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    def first_page(canvas, doc):
        if logo is not None and logo_size:
            w, h = logo_size
            canvas.drawImage(str(logo), pagesize[0] - 18 * mm - w, pagesize[1] - 8 * mm - h, width=w, height=h,
                             mask="auto", preserveAspectRatio=True)
        footer(canvas, doc)

    op = ctx.begin_op("pdf_create_report", 3 if dest.exists() else 2, {"output_path": str(dest), "title": a.title})
    existed = dest.exists()
    if existed:
        op.backup(dest, "overwritten")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    SimpleDocTemplate(str(tmp), pagesize=pagesize, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm,
                      bottomMargin=18 * mm, title=a.title, author="Star Desk").build(
        story, onFirstPage=first_page, onLaterPages=footer)
    os.replace(tmp, dest)
    if not existed:
        op.created(dest)
    n, thumbs = pdf_thumbnails(dest)
    data = {"path": str(dest), "pages": n, **({"brand": brand_used} if brand_used else {}),
            **({"brand_note": brand_note} if brand_note else {})}
    return ToolResult(True, f"Created report {dest.name} ({n} page(s))" + (" with the company logo" if brand_used else ""),
                      data=data,
                      outputs=[str(dest)], preview={"kind": "pdf", "path": str(dest), "pages": n, "thumbnails": thumbs},
                      op_id=op.commit(f"Created report {dest.name}"))
