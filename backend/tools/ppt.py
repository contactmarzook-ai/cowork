"""PowerPoint (.pptx) tools: read and create decks (SPEC §15.3)."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

from tools.base import ToolContext, ToolResult, tool
from tools.preview import text_preview

PPT_EXT = {".pptx", ".potx", ".pptm"}
MAX_BULLETS_PER_SLIDE = 10
MAX_TABLE_ROWS_PER_SLIDE = 12
ACCENT = (0x4F, 0x46, 0xE5)  # indigo, matches the app
DARK = (0x1E, 0x29, 0x3B)


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------
def read_pptx(path: Path, max_chars: int = 20000) -> dict:
    from pptx import Presentation

    prs = Presentation(str(path))
    slides, used, truncated = [], 0, False
    for i, s in enumerate(prs.slides, start=1):
        if used >= max_chars:
            truncated = True
            break
        title = ""
        if s.shapes.title is not None and s.shapes.title.has_text_frame:
            title = s.shapes.title.text_frame.text.strip()
        bullets, tables = [], []
        for sh in s.shapes:
            if s.shapes.title is not None and sh.shape_id == s.shapes.title.shape_id:
                continue
            if sh.has_text_frame:
                for p in sh.text_frame.paragraphs:
                    t = "".join(r.text for r in p.runs).strip()
                    if t:
                        bullets.append({"text": t, "level": p.level})
            if getattr(sh, "has_table", False) and sh.has_table:
                rows = [[c.text.strip() for c in r.cells] for r in sh.table.rows]
                if rows:
                    tables.append({"columns": rows[0], "rows": rows[1:]})
        notes = ""
        if s.has_notes_slide and s.notes_slide.notes_text_frame is not None:
            notes = s.notes_slide.notes_text_frame.text.strip()
        slide = {"index": i, "layout": s.slide_layout.name, "title": title, "bullets": bullets, "tables": tables,
                 "notes": notes}
        used += len(title) + sum(len(b["text"]) for b in bullets) + len(notes)
        slides.append(slide)
    w, h = prs.slide_width, prs.slide_height
    return {"slides": slides, "count": len(prs.slides), "aspect": f"{w / h:.2f}" if h else None,
            "truncated": truncated}


def slides_to_text(slides: list[dict]) -> str:
    out = []
    for s in slides:
        lines = [f"Slide {s['index']}: {s['title'] or '(no title)'}"]
        for b in s["bullets"]:
            lines.append("  " * (b.get("level") or 0) + "• " + b["text"])
        for t in s["tables"]:
            lines.append("| " + " | ".join(t["columns"]) + " |")
            for r in t["rows"]:
                lines.append("| " + " | ".join(r) + " |")
        if s.get("notes"):
            lines.append(f"  [notes] {s['notes']}")
        out.append("\n".join(lines))
    return "\n\n".join(out)


def pptx_preview(path: Path) -> dict:
    info = read_pptx(path, 60000)
    p = text_preview(slides_to_text(info["slides"]), str(path))
    p["slides"] = info["slides"][:60]
    return p


class ReadArgs(BaseModel):
    path: str = Field(..., description="The .pptx file")
    max_chars: int = Field(20000, ge=500, le=200000)


@tool("ppt_read", tier=1, risk="read", group="ppt", summarize=lambda a: f"Read {Path(a.path).name}")
def ppt_read(ctx: ToolContext, a: ReadArgs) -> ToolResult:
    """Read a PowerPoint deck: slide titles, bullet text, tables and speaker notes."""
    p = ctx.path(a.path, must_exist=True)
    if p.suffix.lower() not in PPT_EXT:
        return ToolResult(False, "ppt_read only reads .pptx files")
    info = read_pptx(p, a.max_chars)
    return ToolResult(True, f"{p.name}: {info['count']} slide(s)", data=info,
                      preview=text_preview(slides_to_text(info["slides"]), str(p)))


# ---------------------------------------------------------------------------
# creating
# ---------------------------------------------------------------------------
class Bullet(BaseModel):
    text: str
    level: int = Field(0, ge=0, le=2)


class SlideTable(BaseModel):
    columns: list[str]
    rows: list[list[Any]] = Field(default_factory=list)


class ChartSeries(BaseModel):
    name: str
    values: list[float]


class SlideChart(BaseModel):
    type: Literal["column", "bar", "line", "pie"] = "column"
    categories: list[str]
    series: list[ChartSeries] = Field(..., min_length=1)


class SlideSpec(BaseModel):
    title: str
    bullets: list[Union[str, Bullet]] = Field(default_factory=list)
    table: Optional[SlideTable] = None
    chart: Optional[SlideChart] = None
    notes: Optional[str] = None
    kind: Literal["bullets", "table", "section", "summary"] = "bullets"


class CreateArgs(BaseModel):
    output_path: str = Field(..., description="Target .pptx file")
    title: str = Field(..., description="Deck title (title slide)")
    subtitle: Optional[str] = Field(None, description="e.g. date / team / author")
    slides: list[SlideSpec] = Field(..., description="Content slides in order")
    template_path: Optional[str] = Field(None, description="Optional .pptx/.potx whose theme and layouts are used")
    use_brand_kit: SkipJsonSchema[bool] = True  # Brand Kit defaults (SPEC §21.3); not shown to the model


def _tier(ctx: ToolContext, path: str) -> tuple[int, str]:
    return (3, "overwrite") if ctx.path(path).exists() else (2, "create")


def _rgb(c):
    from pptx.dml.color import RGBColor

    return RGBColor(*c)


def _layout(prs, idx: int):
    layouts = prs.slide_layouts
    return layouts[idx] if idx < len(layouts) else layouts[len(layouts) - 1]


def _body_placeholder(slide):
    for ph in slide.placeholders:
        if ph.placeholder_format.idx == 1:
            return ph
    for ph in slide.placeholders:
        if ph.placeholder_format.idx != 0:
            return ph
    return None


def _font_size(n: int) -> int:
    return 24 if n <= 5 else 20 if n <= 7 else 18 if n <= 9 else 16


def _chunks(items: list, size: int) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)] or [[]]


def _norm_bullets(items: list[Union[str, Bullet]]) -> list[Bullet]:
    return [b if isinstance(b, Bullet) else Bullet(text=str(b)) for b in items]


def _set_title(slide, text: str, styled: bool) -> None:
    from pptx.util import Pt

    if slide.shapes.title is None:
        return
    tf = slide.shapes.title.text_frame
    tf.text = text
    if styled:
        for p in tf.paragraphs:
            for r in p.runs:
                r.font.bold = True
                r.font.size = Pt(32)
                r.font.color.rgb = _rgb(DARK)


def _fill_bullets(slide, bullets: list[Bullet], styled: bool, prs) -> None:
    from pptx.util import Emu, Pt

    body = _body_placeholder(slide)
    if body is None:
        left, top = Emu(int(prs.slide_width * 0.06)), Emu(int(prs.slide_height * 0.22))
        body = slide.shapes.add_textbox(left, top, Emu(int(prs.slide_width * 0.88)), Emu(int(prs.slide_height * 0.7)))
    tf = body.text_frame
    tf.word_wrap = True
    size = _font_size(len(bullets))
    for i, b in enumerate(bullets):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = b.text
        p.level = b.level
        if styled:
            for r in p.runs:
                r.font.size = Pt(size - 2 * b.level)
                r.font.color.rgb = _rgb(DARK)


def _add_table(slide, prs, columns: list, rows: list[list]) -> None:
    from pptx.util import Emu, Pt

    ncols = max([len(columns)] + [len(r) for r in rows]) or 1
    left, top = Emu(int(prs.slide_width * 0.05)), Emu(int(prs.slide_height * 0.22))
    width = Emu(int(prs.slide_width * 0.9))
    row_h = Emu(int(prs.slide_height * 0.055))
    shape = slide.shapes.add_table(len(rows) + 1, ncols, left, top, width, Emu(row_h * (len(rows) + 1)))
    t = shape.table
    size = 14 if len(rows) <= 8 else 12
    for c in range(ncols):
        cell = t.cell(0, c)
        cell.text = str(columns[c]) if c < len(columns) else ""
        for p in cell.text_frame.paragraphs:
            for r in p.runs:
                r.font.bold = True
                r.font.size = Pt(size)
    for ri, row in enumerate(rows, start=1):
        for c in range(ncols):
            v = row[c] if c < len(row) else ""
            cell = t.cell(ri, c)
            cell.text = "" if v is None else (f"{v:,.2f}" if isinstance(v, float) else str(v))
            for p in cell.text_frame.paragraphs:
                for r in p.runs:
                    r.font.size = Pt(size)


def _add_chart(slide, prs, chart: SlideChart) -> None:
    """A native, editable PowerPoint chart (SPEC §32.3)."""
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.util import Emu, Pt

    kind = {"column": XL_CHART_TYPE.COLUMN_CLUSTERED, "bar": XL_CHART_TYPE.BAR_CLUSTERED,
            "line": XL_CHART_TYPE.LINE_MARKERS, "pie": XL_CHART_TYPE.PIE}[chart.type]
    data = CategoryChartData()
    data.categories = [str(c) for c in chart.categories]
    n = len(chart.categories)
    for s in (chart.series[:1] if chart.type == "pie" else chart.series):
        vals = list(s.values[:n]) + [None] * max(0, n - len(s.values))
        data.add_series(s.name, vals)
    left, top = Emu(int(prs.slide_width * 0.07)), Emu(int(prs.slide_height * 0.2))
    gf = slide.shapes.add_chart(kind, left, top, Emu(int(prs.slide_width * 0.86)),
                                Emu(int(prs.slide_height * 0.72)), data)
    ch = gf.chart
    ch.font.size = Pt(14)
    ch.has_legend = chart.type == "pie" or len(chart.series) > 1
    if ch.has_legend:
        ch.legend.position = XL_LEGEND_POSITION.BOTTOM
        ch.legend.include_in_layout = False
    if chart.type != "pie":
        ch.plots[0].has_data_labels = n <= 12 and len(chart.series) == 1
        if ch.plots[0].has_data_labels:
            ch.plots[0].data_labels.number_format = '#,##0.##'
            ch.plots[0].data_labels.number_format_is_linked = False
        if chart.type in ("column", "bar") and len(chart.series) == 1:
            fill = ch.plots[0].series[0].format.fill
            fill.solid()
            fill.fore_color.rgb = _rgb(ACCENT)


def _remove_empty_placeholders(slide) -> None:
    for ph in list(slide.placeholders):
        if ph.has_text_frame and not ph.text_frame.text.strip():
            ph._element.getparent().remove(ph._element)


def _band(slide, prs) -> None:
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Emu

    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, Emu(int(prs.slide_height * 0.04)))
    bar.fill.solid()
    bar.fill.fore_color.rgb = _rgb(ACCENT)
    bar.line.fill.background()


def build_pptx(dest: Path, a: CreateArgs, template: Path | None) -> int:
    from pptx import Presentation
    from pptx.util import Inches, Pt

    if template:
        prs = Presentation(str(template))
        # drop the template's own slides, keep masters/layouts/theme
        sld_ids = prs.slides._sldIdLst
        for sld in list(sld_ids):
            prs.part.drop_rel(sld.rId)
            sld_ids.remove(sld)
        styled = False
    else:
        prs = Presentation()
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
        styled = True

    # title slide
    s = prs.slides.add_slide(_layout(prs, 0))
    _set_title(s, a.title, False)
    if styled and s.shapes.title is not None:
        for p in s.shapes.title.text_frame.paragraphs:
            for r in p.runs:
                r.font.bold = True
                r.font.size = Pt(40)
                r.font.color.rgb = _rgb(DARK)
    sub = next((ph for ph in s.placeholders if ph.placeholder_format.idx == 1), None)
    if sub is not None:
        if a.subtitle:
            sub.text_frame.text = a.subtitle
        else:
            sub._element.getparent().remove(sub._element)
    if styled:
        _band(s, prs)

    for spec in a.slides:
        bullets = _norm_bullets(spec.bullets)
        if spec.kind == "section":
            sl = prs.slides.add_slide(_layout(prs, 2))
            _set_title(sl, spec.title, styled)
            _remove_empty_placeholders(sl)
            if styled:
                _band(sl, prs)
            if spec.notes:
                sl.notes_slide.notes_text_frame.text = spec.notes
            continue
        if spec.chart is not None:
            sl = prs.slides.add_slide(_layout(prs, 5 if len(prs.slide_layouts) > 5 else 1))
            _set_title(sl, spec.title, styled)
            _add_chart(sl, prs, spec.chart)
            _remove_empty_placeholders(sl)
            if styled:
                _band(sl, prs)
            if spec.notes:
                sl.notes_slide.notes_text_frame.text = spec.notes
            if spec.table is None and not bullets:
                continue
        if spec.table is not None:
            chunks = _chunks(spec.table.rows, MAX_TABLE_ROWS_PER_SLIDE)
            for ci, rows in enumerate(chunks):
                sl = prs.slides.add_slide(_layout(prs, 5 if len(prs.slide_layouts) > 5 else 1))
                _set_title(sl, spec.title + (" (cont.)" if ci else ""), styled)
                _add_table(sl, prs, spec.table.columns, rows)
                _remove_empty_placeholders(sl)
                if styled:
                    _band(sl, prs)
                if spec.notes and ci == 0:
                    sl.notes_slide.notes_text_frame.text = spec.notes
            if not bullets:
                continue
        for ci, chunk in enumerate(_chunks(bullets, MAX_BULLETS_PER_SLIDE)):
            sl = prs.slides.add_slide(_layout(prs, 1))
            title = spec.title + (" (cont.)" if ci else "")
            _set_title(sl, title, styled)
            if spec.kind == "summary" and styled and sl.shapes.title is not None:
                tshape = sl.shapes.title
                tshape.fill.solid()
                tshape.fill.fore_color.rgb = _rgb(ACCENT)
                for p in tshape.text_frame.paragraphs:
                    for r in p.runs:
                        r.font.color.rgb = _rgb((0xFF, 0xFF, 0xFF))
            if chunk:
                _fill_bullets(sl, chunk, styled, prs)
            _remove_empty_placeholders(sl)
            if styled and spec.kind != "summary":
                _band(sl, prs)
            if spec.notes and ci == 0:
                sl.notes_slide.notes_text_frame.text = spec.notes

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    prs.save(str(tmp))
    tmp.replace(dest)
    return len(prs.slides)


@tool("ppt_create", tier=2, risk="create", group="ppt", classify=lambda c, a: _tier(c, a.output_path),
      summarize=lambda a: f"Create deck {Path(a.output_path).name}")
def ppt_create(ctx: ToolContext, a: CreateArgs) -> ToolResult:
    """Create a PowerPoint deck: a title slide, then bullet / table / section / summary slides (with speaker notes).
    Long bullet lists and tables continue automatically on extra slides."""
    dest = ctx.path(a.output_path, for_write=True)
    if dest.suffix.lower() != ".pptx":
        return ToolResult(False, "output_path must end with .pptx")
    template = ctx.path(a.template_path, must_exist=True) if a.template_path else None
    if template is not None and template.suffix.lower() not in PPT_EXT:
        return ToolResult(False, "template_path must be a .pptx/.potx file")
    brand_used, brand_note = [], None
    if template is None and a.use_brand_kit:
        from core import brand

        template, brand_note = brand.file_for(ctx.settings, "ppt_template_path")
        if template is not None:
            brand_used.append("master deck")
    existed = dest.exists()
    op = ctx.begin_op("ppt_create", 3 if existed else 2, {"output_path": str(dest)})
    if existed:
        op.backup(dest, "overwritten")
    n = build_pptx(dest, a, template)
    if not existed:
        op.created(dest)
    op_id = op.commit(f"{'Overwrote' if existed else 'Created'} {dest.name}")
    data = {"path": str(dest), "slides": n, **({"brand": brand_used} if brand_used else {}),
            **({"brand_note": brand_note} if brand_note else {})}
    return ToolResult(True, f"{'Overwrote' if existed else 'Created'} {dest.name} ({n} slides)"
                      + (" with the company master deck" if brand_used else ""),
                      data=data, op_id=op_id, outputs=[str(dest)],
                      preview=pptx_preview(dest))
