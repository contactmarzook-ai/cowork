"""Word (.docx) tools: read, create, fill templates (SPEC §15.2)."""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any, Optional, Union

from pydantic import BaseModel, Field
from pydantic.json_schema import SkipJsonSchema

from security.backup import unique_path
from tools.base import ToolContext, ToolResult, tool
from tools.preview import text_preview

WORD_EXT = {".docx", ".dotx", ".docm"}
PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\- ]+?)\s*\}\}")
_NUM_RE = re.compile(r"^[-+]?[\d,.\s]*\d[%]?$|^[-+]?[$€£₹]\s?[\d,.]+$")


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------
def _iter_block_items(doc):
    """Paragraphs and tables of the body in document order."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = doc.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            yield Paragraph(child, doc)
        elif tag == "tbl":
            yield Table(child, doc)


def _heading_level(style_name: str) -> int | None:
    if not style_name:
        return None
    if style_name == "Title":
        return 0
    m = re.match(r"Heading\s*(\d)", style_name)
    return int(m.group(1)) if m else None


def _table_rows(table) -> list[list[str]]:
    rows = []
    for r in table.rows:
        cells, prev = [], None
        for c in r.cells:  # merged cells repeat the same _tc: keep one copy
            if prev is not None and c._tc is prev:
                continue
            prev = c._tc
            cells.append(c.text.strip())
        rows.append(cells)
    return rows


def read_docx(path: Path, max_chars: int = 20000, include_tables: bool = True) -> dict:
    import docx
    from docx.table import Table

    doc = docx.Document(str(path))
    blocks: list[dict] = []
    headings: list[str] = []
    used = 0
    t_index = 0
    truncated = False
    for item in _iter_block_items(doc):
        if used >= max_chars:
            truncated = True
            break
        if isinstance(item, Table):
            if include_tables:
                rows = _table_rows(item)
                if rows:
                    blocks.append({"type": "table", "index": t_index, "columns": rows[0], "rows": rows[1:]})
                    used += sum(len(" ".join(r)) for r in rows)
            t_index += 1
            continue
        text = item.text.strip()
        if not text:
            continue
        style = item.style.name if item.style is not None else ""
        lvl = _heading_level(style)
        if lvl is not None:
            blocks.append({"type": "heading", "level": lvl, "text": text})
            headings.append(text)
        else:
            b = {"type": "paragraph", "text": text}
            if style and style != "Normal":
                b["style"] = style
            blocks.append(b)
        used += len(text)
    placeholders = sorted(set(PLACEHOLDER_RE.findall(_all_text(doc))))
    return {"blocks": blocks, "headings": headings, "placeholders": placeholders, "tables": t_index,
            "truncated": truncated}


def _all_text(doc) -> str:
    parts = [p.text for p in _all_paragraphs(doc)]
    return "\n".join(parts)


def blocks_to_text(blocks: list[dict]) -> str:
    out = []
    for b in blocks:
        if b["type"] == "heading":
            out.append(("#" * max(1, b["level"])) + " " + b["text"])
        elif b["type"] == "paragraph":
            out.append(b["text"])
        elif b["type"] == "table":
            rows = [b["columns"]] + b["rows"]
            out.append("\n".join("| " + " | ".join(r) + " |" for r in rows))
    return "\n\n".join(out)


def docx_preview(path: Path) -> dict:
    info = read_docx(path, max_chars=60000)
    return text_preview(blocks_to_text(info["blocks"]), str(path))


class ReadArgs(BaseModel):
    path: str = Field(..., description="The .docx file")
    max_chars: int = Field(20000, ge=500, le=200000)
    include_tables: bool = True


@tool("word_read", tier=1, risk="read", group="word", summarize=lambda a: f"Read {Path(a.path).name}")
def word_read(ctx: ToolContext, a: ReadArgs) -> ToolResult:
    """Read a Word document: headings, paragraphs and tables in order, plus any {{placeholders}} it contains."""
    p = ctx.path(a.path, must_exist=True)
    if p.suffix.lower() not in WORD_EXT:
        return ToolResult(False, "word_read only reads .docx files (use read_text_file for plain text)")
    info = read_docx(p, a.max_chars, a.include_tables)
    n_par = sum(1 for b in info["blocks"] if b["type"] == "paragraph")
    summary = f"{p.name}: {len(info['headings'])} heading(s), {n_par} paragraph(s), {info['tables']} table(s)"
    if info["placeholders"]:
        summary += f", placeholders: {', '.join(info['placeholders'][:10])}"
    return ToolResult(True, summary, data=info, preview=text_preview(blocks_to_text(info["blocks"]), str(p)))


# ---------------------------------------------------------------------------
# creating
# ---------------------------------------------------------------------------
class TableSpec(BaseModel):
    columns: list[str]
    rows: list[list[Any]] = Field(default_factory=list)


class Section(BaseModel):
    heading: Optional[str] = None
    level: int = Field(1, ge=1, le=3)
    paragraphs: list[str] = Field(default_factory=list)
    bullets: list[str] = Field(default_factory=list)
    numbered: list[str] = Field(default_factory=list)
    table: Optional[TableSpec] = None


class CreateArgs(BaseModel):
    output_path: str = Field(..., description="Target .docx file")
    title: Optional[str] = None
    subtitle: Optional[str] = Field(None, description="e.g. date, author or meeting details under the title")
    content: Optional[str] = Field(None, description="Body in simple Markdown: # headings, paragraphs, - bullets, 1. numbered, | tables |")
    sections: Optional[list[Section]] = Field(None, description="Alternative to content: structured sections")
    template_path: Optional[str] = Field(None, description="Optional existing .docx whose styles/letterhead are reused")
    use_brand_kit: SkipJsonSchema[bool] = True  # Brand Kit defaults (SPEC §21.3); not shown to the model


def _new_output_tier(ctx: ToolContext, path: str) -> tuple[int, str]:
    return (3, "overwrite") if ctx.path(path).exists() else (2, "create")


def _md_sections(text: str) -> list[dict]:
    """Markdown → generic blocks (heading/paragraph/bullets/numbered/table)."""
    from tools.pdf_ocr import markdown_to_blocks

    out = []
    numbered_re = re.compile(r"^\s*\d+[.)]\s+")
    lines = text.splitlines()
    numbered_items = {numbered_re.sub("", ln).strip() for ln in lines if numbered_re.match(ln)}
    for b in markdown_to_blocks(text):
        if b["type"] == "bullets" and b["items"] and all(i in numbered_items for i in b["items"]):
            out.append({"type": "numbered", "items": b["items"]})
        else:
            out.append(b)
    return out


def _sections_to_blocks(sections: list[Section]) -> list[dict]:
    blocks: list[dict] = []
    for s in sections:
        if s.heading:
            blocks.append({"type": "heading", "text": s.heading, "level": s.level})
        for p in s.paragraphs:
            blocks.append({"type": "paragraph", "text": p})
        if s.bullets:
            blocks.append({"type": "bullets", "items": s.bullets})
        if s.numbered:
            blocks.append({"type": "numbered", "items": s.numbered})
        if s.table:
            blocks.append({"type": "table", "columns": s.table.columns, "rows": s.table.rows})
    return blocks


def _add_inline(par, text: str) -> None:
    """Add text with **bold** and *italic* markers as runs."""
    for part in re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*)", text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            par.add_run(part[2:-2]).bold = True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            par.add_run(part[1:-1]).italic = True
        else:
            par.add_run(part)


def _style(doc, *names: str):
    for n in names:
        try:
            return doc.styles[n]
        except KeyError:
            continue
    return None


def _add_table(doc, columns: list, rows: list[list]) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    ncols = max([len(columns)] + [len(r) for r in rows]) if (columns or rows) else 1
    t = doc.add_table(rows=1, cols=ncols)
    st = _style(doc, "Light Grid Accent 1", "Table Grid")
    if st is not None:
        t.style = st
    for i in range(ncols):
        cell = t.rows[0].cells[i]
        cell.text = ""
        run = cell.paragraphs[0].add_run(str(columns[i]) if i < len(columns) else "")
        run.bold = True
    for r in rows:
        cells = t.add_row().cells
        for i in range(ncols):
            v = r[i] if i < len(r) else ""
            s = "" if v is None else (f"{v:,.2f}" if isinstance(v, float) else str(v))
            cells[i].text = s
            if s and _NUM_RE.match(s.strip()):
                cells[i].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    doc.add_paragraph()


def build_docx(dest: Path, title: str | None, subtitle: str | None, blocks: list[dict],
               template: Path | None = None) -> None:
    import docx
    from docx.shared import Pt

    if template:
        doc = docx.Document(str(template))
        body = doc.element.body
        for child in list(body.iterchildren()):
            if not child.tag.endswith("}sectPr"):  # keep page setup / headers / footers
                body.remove(child)
    else:
        doc = docx.Document()
        normal = doc.styles["Normal"]
        normal.font.name = "Calibri"
        normal.font.size = Pt(11)
    if title:
        doc.add_heading(title, level=0)
    if subtitle:
        p = doc.add_paragraph()
        r = p.add_run(subtitle)
        r.italic = True
    for b in blocks:
        t = b.get("type")
        if t == "heading":
            doc.add_heading(str(b.get("text", "")), level=min(max(int(b.get("level", 1)), 1), 3))
        elif t == "paragraph":
            _add_inline(doc.add_paragraph(), str(b.get("text", "")))
        elif t in ("bullets", "numbered"):
            style = _style(doc, "List Bullet" if t == "bullets" else "List Number")
            for item in b.get("items", []):
                par = doc.add_paragraph(style=style) if style is not None else doc.add_paragraph(
                    ("• " if t == "bullets" else "") + "")
                _add_inline(par, str(item))
        elif t == "table":
            _add_table(doc, list(b.get("columns") or []), [list(r) for r in (b.get("rows") or [])])
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    doc.save(str(tmp))
    tmp.replace(dest)


def _write_output(ctx: ToolContext, tool_name: str, dest: Path, args: dict, writer) -> tuple[str, bool]:
    existed = dest.exists()
    op = ctx.begin_op(tool_name, 3 if existed else 2, args)
    if existed:
        op.backup(dest, "overwritten")
    writer()
    if not existed:
        op.created(dest)
    return op.commit(f"{'Overwrote' if existed else 'Created'} {dest.name}"), existed


@tool("word_create", tier=2, risk="create", group="word", classify=lambda c, a: _new_output_tier(c, a.output_path),
      summarize=lambda a: f"Create {Path(a.output_path).name}")
def word_create(ctx: ToolContext, a: CreateArgs) -> ToolResult:
    """Create a formatted Word document (memo, meeting minutes, report, letter) from Markdown `content` or `sections`."""
    dest = ctx.path(a.output_path, for_write=True)
    if dest.suffix.lower() != ".docx":
        return ToolResult(False, "output_path must end with .docx")
    template = ctx.path(a.template_path, must_exist=True) if a.template_path else None
    if template is not None and template.suffix.lower() not in WORD_EXT:
        return ToolResult(False, "template_path must be a .docx/.dotx file")
    brand_used, brand_note = [], None
    if template is None and a.use_brand_kit:
        from core import brand

        template, brand_note = brand.file_for(ctx.settings, "word_template_path")
        if template is not None:
            brand_used.append("letterhead")
    blocks = _sections_to_blocks(a.sections) if a.sections else _md_sections(a.content or "")
    if not blocks and not a.title:
        return ToolResult(False, "Nothing to write: give a title and content or sections")
    op_id, existed = _write_output(ctx, "word_create", dest, {"output_path": str(dest)},
                                   lambda: build_docx(dest, a.title, a.subtitle, blocks, template))
    data = {"path": str(dest), **({"brand": brand_used} if brand_used else {}),
            **({"brand_note": brand_note} if brand_note else {})}
    return ToolResult(True, f"{'Overwrote' if existed else 'Created'} {dest.name} ({len(blocks)} block(s))"
                      + (" on the company letterhead" if brand_used else ""),
                      data=data, op_id=op_id, outputs=[str(dest)], preview=docx_preview(dest))


# ---------------------------------------------------------------------------
# template filling
# ---------------------------------------------------------------------------
def _all_paragraphs(doc):
    """Every paragraph: body, tables (nested), headers and footers."""

    def from_container(c):
        for p in c.paragraphs:
            yield p
        for t in getattr(c, "tables", []):
            for row in t.rows:
                seen = set()
                for cell in row.cells:
                    if id(cell._tc) in seen:
                        continue
                    seen.add(id(cell._tc))
                    yield from from_container(cell)

    yield from from_container(doc)
    for s in doc.sections:
        for part in (s.header, s.footer, s.first_page_header, s.first_page_footer, s.even_page_header,
                     s.even_page_footer):
            try:
                if part is not None and not part.is_linked_to_previous:
                    yield from from_container(part)
            except Exception:
                continue


def replace_in_paragraph(par, values: dict[str, str], filled: set[str], missing: set[str]) -> None:
    """Replace {{name}} even when Word split it over several runs; formatting of the first run is kept."""
    runs = par.runs
    if not runs:
        return
    full = "".join(r.text for r in runs)
    if "{{" not in full:
        return
    matches = list(PLACEHOLDER_RE.finditer(full))
    if not matches:
        return
    # run boundaries
    bounds, pos = [], 0
    for r in runs:
        bounds.append((pos, pos + len(r.text)))
        pos += len(r.text)
    texts = [r.text for r in runs]
    for m in reversed(matches):  # right-to-left keeps earlier offsets valid
        key = m.group(1).strip()
        if key not in values:
            missing.add(key)
            continue
        filled.add(key)
        start, end = m.span()
        first = next(i for i, (s, e) in enumerate(bounds) if s <= start < e)
        last = next(i for i, (s, e) in enumerate(bounds) if s < end <= e)
        s0 = start - bounds[first][0]
        if first == last:
            texts[first] = texts[first][:s0] + str(values[key]) + texts[first][end - bounds[first][0]:]
        else:
            texts[first] = texts[first][:s0] + str(values[key])
            for i in range(first + 1, last):
                texts[i] = ""
            texts[last] = texts[last][end - bounds[last][0]:]
    for r, t in zip(runs, texts):
        if r.text != t:
            r.text = t


def _row_placeholders(row) -> set[str]:
    txt = " ".join(c.text for c in row.cells)
    return {m.strip() for m in PLACEHOLDER_RE.findall(txt)}


def _fill_table_rows(doc, tables: dict[str, list], filled: set[str]) -> None:
    from docx.table import _Row

    def all_tables(container):
        for t in container.tables:
            yield t
            for row in t.rows:
                for cell in row.cells:
                    yield from all_tables(cell)

    for t in list(all_tables(doc)):
        for row in list(t.rows):
            names = _row_placeholders(row)
            for name, data in tables.items():
                fields = {n for n in names if n == name or n.startswith(name + ".")}
                if not fields:
                    continue
                tr = row._tr
                for entry in data:
                    new_tr = copy.deepcopy(tr)
                    tr.addprevious(new_tr)
                    new_row = _Row(new_tr, t)
                    if isinstance(entry, dict):
                        vals = {f"{name}.{k}": "" if v is None else str(v) for k, v in entry.items()}
                        vals.setdefault(name, "")
                        for f in fields:
                            vals.setdefault(f, "")
                        for cell in new_row.cells:
                            for p in cell.paragraphs:
                                replace_in_paragraph(p, vals, set(), set())
                    else:
                        seq = ["" if v is None else str(v) for v in entry]
                        seen, i = set(), 0
                        for cell in new_row.cells:
                            if id(cell._tc) in seen:
                                continue
                            seen.add(id(cell._tc))
                            val = seq[i] if i < len(seq) else ""
                            i += 1
                            ps = cell.paragraphs
                            if ps and ps[0].runs:
                                ps[0].runs[0].text = val
                                for r in ps[0].runs[1:]:
                                    r.text = ""
                                for extra in ps[1:]:
                                    for r in extra.runs:
                                        r.text = ""
                            else:
                                cell.text = val
                tr.getparent().remove(tr)
                filled.add(name)
                break


class FillArgs(BaseModel):
    template_path: str = Field(..., description="The .docx template containing {{placeholders}}")
    output_path: Optional[str] = Field(None, description="Where to save the filled copy (default: <template>_filled.docx)")
    values: dict[str, Union[str, int, float]] = Field(default_factory=dict,
                                                      description="Placeholder name → text, e.g. {\"client_name\": \"Acme\"}")
    tables: dict[str, list[Union[dict[str, Any], list[Any]]]] = Field(
        default_factory=dict,
        description="Repeat a table row per item: name → rows. The template row holds {{name.field}} cells")


def _fill_dest(ctx: ToolContext, a: FillArgs) -> Path:
    src = ctx.path(a.template_path)
    if a.output_path:
        return ctx.path(a.output_path, for_write=True)
    return unique_path(src.with_name(src.stem + "_filled.docx"))


def _fill_tier(ctx: ToolContext, a: FillArgs) -> tuple[int, str]:
    return (3, "overwrite") if a.output_path and ctx.path(a.output_path).exists() else (2, "create")


def fill_template(src: Path, dest: Path, values: dict[str, Any], tables: dict[str, list]) -> dict:
    import docx

    doc = docx.Document(str(src))
    filled: set[str] = set()
    missing: set[str] = set()
    if tables:
        _fill_table_rows(doc, tables, filled)
    vals = {k: "" if v is None else str(v) for k, v in values.items()}
    for p in _all_paragraphs(doc):
        replace_in_paragraph(p, vals, filled, missing)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    doc.save(str(tmp))
    tmp.replace(dest)
    unused = sorted(set(values) - filled) + sorted(set(tables) - filled)
    return {"filled": sorted(filled), "missing": sorted(missing - filled), "unused": unused}


@tool("word_fill_template", tier=2, risk="create", group="word", classify=_fill_tier,
      summarize=lambda a: f"Fill template {Path(a.template_path).name}")
def word_fill_template(ctx: ToolContext, a: FillArgs) -> ToolResult:
    """Fill {{placeholder}} fields (and repeating table rows) in a .docx template — letters, NOCs, invoices, contracts.
    Formatting is preserved and the template itself is never changed. Use word_read first to see the placeholders."""
    src = ctx.path(a.template_path, must_exist=True)
    if src.suffix.lower() not in WORD_EXT:
        return ToolResult(False, "template_path must be a .docx file")
    dest = _fill_dest(ctx, a)
    if dest.suffix.lower() != ".docx":
        return ToolResult(False, "output_path must end with .docx")
    if dest.resolve() == src.resolve():
        return ToolResult(False, "output_path must be a new file — the template is never overwritten")
    result: dict = {}

    def write():
        result.update(fill_template(src, dest, a.values, a.tables))

    op_id, existed = _write_output(ctx, "word_fill_template", dest, {"template": str(src), "output_path": str(dest)},
                                   write)
    summary = f"Filled {len(result['filled'])} field(s) → {dest.name}"
    if result["missing"]:
        summary += f"; still empty: {', '.join(result['missing'])}"
    return ToolResult(True, summary, data={"path": str(dest), **result}, op_id=op_id, outputs=[str(dest)],
                      preview=docx_preview(dest))
