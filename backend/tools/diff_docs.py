"""Deterministic document comparison and redline (SPEC §23.2).

Paragraphs/clauses are extracted and matched in Python (difflib), so the model only receives the clauses that
changed — small local models summarize those quickly and accurately instead of reading two whole contracts.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from tools.base import ToolContext, ToolResult, tool

DOC_EXT = {".docx", ".pdf", ".txt", ".md"}
OUT_EXT = {".docx", ".xlsx"}
MODIFIED_RATIO = 0.55
MODEL_CHANGES = 80
MODEL_TEXT = 600
PREVIEW_ROWS = 300
RED, GREEN, AMBER = "C00000", "0A7F3F", "B26A00"
_CLAUSE = re.compile(r"^\s*((?:\d+\.)*\d+[.)]?|[A-Z][.)]|\([a-z0-9]+\)|Article\s+\w+|Section\s+[\d.]+|Clause\s+[\d.]+)\s+",
                     re.IGNORECASE)
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
                         " ": " ", "…": "..."})


@dataclass
class Para:
    text: str  # original (whitespace tidied)
    norm: str  # comparison key
    section: str


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).translate(_QUOTES)
    return re.sub(r"\s+", " ", t).strip()


def _is_heading_text(t: str) -> bool:
    letters = [c for c in t if c.isalpha()]
    return 2 < len(t) <= 80 and bool(letters) and all(c.isupper() for c in letters) and not t.endswith(".")


def _clause_no(t: str) -> str | None:
    m = _CLAUSE.match(t)
    return m.group(1).rstrip(".)").strip() if m else None


def _paras_from_lines(blocks: list[tuple[str, bool]]) -> list[Para]:
    """``blocks``: (text, is_heading). Section = nearest heading › clause number (e.g. "Payment › 1.1")."""
    out: list[Para] = []
    heading, clause = "", ""
    for text, is_heading in blocks:
        t = re.sub(r"\s+", " ", text).strip()
        if not t:
            continue
        if is_heading or _is_heading_text(t):
            heading, clause = t[:60], ""
        else:
            clause = _clause_no(t) or clause
        section = " › ".join(x for x in (heading, clause) if x)
        out.append(Para(t, normalize(t), section[:80]))
    return out


def read_docx_paras(path: Path) -> list[Para]:
    import docx
    from docx.table import Table

    from tools.word import _heading_level, _iter_block_items, _table_rows

    doc = docx.Document(str(path))
    blocks: list[tuple[str, bool]] = []
    for item in _iter_block_items(doc):
        if isinstance(item, Table):
            for row in _table_rows(item):
                cells = [c for c in row if c]
                if cells:
                    blocks.append((" | ".join(cells), False))
        else:
            level = _heading_level(item.style.name if item.style is not None else "")
            blocks.append((item.text, level is not None))
    return _paras_from_lines(blocks)


def split_text_paras(text: str) -> list[tuple[str, bool]]:
    """Plain/PDF text → paragraphs: blank lines, clause numbers, and sentence ends before a new capital line."""
    paras: list[str] = []
    cur: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line:
            if cur:
                paras.append(" ".join(cur))
                cur = []
            continue
        starts_new = bool(_CLAUSE.match(line)) or _is_heading_text(line) or line.startswith("#")
        prev_end = cur and cur[-1].rstrip().endswith((".", ":", ";")) and (line[:1].isupper() or line[:1].isdigit())
        if cur and (starts_new or prev_end):
            paras.append(" ".join(cur))
            cur = []
        cur.append(line)
        if _is_heading_text(line) or line.startswith("#"):
            paras.append(" ".join(cur))
            cur = []
    if cur:
        paras.append(" ".join(cur))
    return [(p.lstrip("# ").strip() if p.startswith("#") else p, p.startswith("#")) for p in paras]


def read_paras(ctx: ToolContext, path: Path) -> list[Para]:
    ext = path.suffix.lower()
    if ext == ".docx":
        return read_docx_paras(path)
    if ext == ".pdf":
        import pymupdf

        from tools.pdf_ocr import extract_pdf_pages

        with pymupdf.open(path) as d:
            n = d.page_count
        pages = extract_pdf_pages(ctx, path, list(range(n)), "auto")
        return _paras_from_lines(split_text_paras("\n\n".join(p["text"] for p in pages)))
    from tools.files import read_text_auto

    return _paras_from_lines(split_text_paras(read_text_auto(path)))


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------
def word_parts(old: str, new: str) -> tuple[list[list], list[list]]:
    """Word-level runs: ([[text, changed], ...] for old, same for new)."""
    a, b = re.findall(r"\S+|\s+", old), re.findall(r"\S+|\s+", new)
    sm = difflib.SequenceMatcher(None, [normalize(x) or " " for x in a], [normalize(x) or " " for x in b],
                                 autojunk=False)
    op_, np_ = [], []

    def push(lst: list[list], text: str, changed: bool) -> None:
        if not text:
            return
        if lst and lst[-1][1] == changed:
            lst[-1][0] += text
        else:
            lst.append([text, changed])

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        push(op_, "".join(a[i1:i2]), tag != "equal")
        push(np_, "".join(b[j1:j2]), tag != "equal")
    return op_, np_


def diff_paras(old: list[Para], new: list[Para]) -> list[dict]:
    """Ordered rows: {type: equal|added|deleted|modified, section, old, new, old_parts, new_parts}."""
    rows: list[dict] = []
    sm = difflib.SequenceMatcher(None, [p.norm for p in old], [p.norm for p in new], autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                p = new[j1 + k]
                rows.append({"type": "equal", "section": p.section, "old": old[i1 + k].text, "new": p.text})
            continue
        olds, news = old[i1:i2], new[j1:j2]
        # greedy pairing of similar paragraphs inside the changed block, keeping order
        used: set[int] = set()
        pairs: dict[int, int] = {}
        for oi, op in enumerate(olds):
            best, best_r = None, MODIFIED_RATIO
            for ni, np in enumerate(news):
                if ni in used or (pairs and ni < max(pairs.values())):
                    continue
                r = difflib.SequenceMatcher(None, op.norm, np.norm, autojunk=False).ratio()
                if r >= best_r:
                    best, best_r = ni, r
            if best is not None:
                pairs[oi] = best
                used.add(best)
        ni = 0
        for oi, op in enumerate(olds):
            if oi in pairs:
                while ni < pairs[oi]:  # insertions before the paired paragraph
                    rows.append({"type": "added", "section": news[ni].section, "old": "", "new": news[ni].text})
                    ni += 1
                np = news[pairs[oi]]
                o_parts, n_parts = word_parts(op.text, np.text)
                rows.append({"type": "modified", "section": np.section or op.section, "old": op.text,
                             "new": np.text, "old_parts": o_parts, "new_parts": n_parts})
                ni = pairs[oi] + 1
            else:
                rows.append({"type": "deleted", "section": op.section, "old": op.text, "new": ""})
        while ni < len(news):
            rows.append({"type": "added", "section": news[ni].section, "old": "", "new": news[ni].text})
            ni += 1
    return rows


def counts(rows: list[dict]) -> dict[str, int]:
    c = {"added": 0, "deleted": 0, "modified": 0, "unchanged": 0}
    for r in rows:
        c["unchanged" if r["type"] == "equal" else r["type"]] += 1
    return c


def _cut(s: str, n: int = MODEL_TEXT) -> str:
    return s if len(s) <= n else s[:n] + "…"


def preview(rows: list[dict], old_path: str, new_path: str) -> dict:
    """Side-by-side rows; runs of unchanged paragraphs collapse to one 'skip' row (2 lines of context kept)."""
    out: list[dict] = []
    changed = [i for i, r in enumerate(rows) if r["type"] != "equal"]
    keep = {j for i in changed for j in range(i - 1, i + 2)}
    skip = 0
    for i, r in enumerate(rows):
        if r["type"] == "equal" and i not in keep:
            skip += 1
            continue
        if skip:
            out.append({"type": "skip", "count": skip})
            skip = 0
        o = r.get("old_parts") or ([[r["old"], r["type"] == "deleted"]] if r["old"] else [])
        n = r.get("new_parts") or ([[r["new"], r["type"] == "added"]] if r["new"] else [])
        out.append({"type": r["type"], "section": r["section"], "old_parts": o, "new_parts": n})
        if len(out) >= PREVIEW_ROWS:
            break
    if skip:
        out.append({"type": "skip", "count": skip})
    return {"kind": "docdiff", "old_path": old_path, "new_path": new_path, "counts": counts(rows), "rows": out,
            "truncated": len(out) >= PREVIEW_ROWS}


# ---------------------------------------------------------------------------
# outputs
# ---------------------------------------------------------------------------
def write_redline(dest: Path, rows: list[dict], old_name: str, new_name: str, template: Path | None = None) -> None:
    import docx
    from docx.enum.text import WD_UNDERLINE
    from docx.shared import Pt, RGBColor

    if template:
        doc = docx.Document(str(template))
        body = doc.element.body
        for child in list(body.iterchildren()):
            if not child.tag.endswith("}sectPr"):
                body.remove(child)
    else:
        doc = docx.Document()
        doc.styles["Normal"].font.name = "Calibri"
        doc.styles["Normal"].font.size = Pt(11)
    doc.add_heading(f"Redline: {new_name} vs {old_name}", level=1)
    c = counts(rows)
    legend = doc.add_paragraph()

    def run(par, text: str, kind: str | None):
        r = par.add_run(text)
        if kind == "del":
            r.font.strike = True
            r.font.color.rgb = RGBColor.from_string(RED)
        elif kind == "ins":
            r.font.underline = WD_UNDERLINE.SINGLE
            r.font.color.rgb = RGBColor.from_string(GREEN)
        return r

    legend.add_run(f"{c['added']} added · {c['deleted']} deleted · {c['modified']} modified · "
                   f"{c['unchanged']} unchanged.  Legend: ").italic = True
    run(legend, "deleted text", "del")
    legend.add_run("  ")
    run(legend, "inserted text", "ins")
    for r in rows:
        p = doc.add_paragraph()
        if r["type"] == "equal":
            run(p, r["new"], None)
        elif r["type"] == "deleted":
            run(p, r["old"], "del")
        elif r["type"] == "added":
            run(p, r["new"], "ins")
        else:  # modified: interleave word-level changes, new order
            o_parts, n_parts = r.get("old_parts") or [], r.get("new_parts") or []
            # walk both part lists: unchanged runs are shared; changed old runs (deleted) precede changed new runs
            oi = 0
            for text, changed in n_parts:
                if changed:
                    while oi < len(o_parts) and o_parts[oi][1]:
                        run(p, o_parts[oi][0], "del")
                        oi += 1
                    run(p, text, "ins")
                else:
                    while oi < len(o_parts) and o_parts[oi][1]:
                        run(p, o_parts[oi][0], "del")
                        oi += 1
                    run(p, text, None)
                    oi += 1
            while oi < len(o_parts):
                if o_parts[oi][1]:
                    run(p, o_parts[oi][0], "del")
                oi += 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    doc.save(str(tmp))
    tmp.replace(dest)


def write_variance(dest: Path, rows: list[dict]) -> None:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Changes"
    ws.append(["Clause / Section", "Change Type", "Old Text", "New Text"])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4F46E5")
    colours = {"Added": GREEN, "Deleted": RED, "Modified": AMBER}
    for r in rows:
        if r["type"] == "equal":
            continue
        kind = r["type"].capitalize()
        ws.append([r["section"] or "-", kind, r["old"], r["new"]])
        ws.cell(ws.max_row, 2).font = Font(bold=True, color=colours[kind])
    for col, width in zip("ABCD", (28, 14, 70, 70)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp.xlsx")
    wb.save(str(tmp))
    tmp.replace(dest)


# ---------------------------------------------------------------------------
# tool
# ---------------------------------------------------------------------------
class CompareArgs(BaseModel):
    old_path: str = Field(..., description="Original .docx/.pdf")
    new_path: str = Field(..., description="Revised .docx/.pdf")
    output_path: Optional[str] = Field(None, description="Optional redline .docx or changes .xlsx")


def _tier(ctx: ToolContext, a: CompareArgs) -> tuple[int, str]:
    if not a.output_path:
        return 1, "read"
    return (3, "overwrite") if ctx.path(a.output_path).exists() else (2, "create")


def _describe(ctx: ToolContext, a: CompareArgs) -> dict:
    dest = ctx.path(a.output_path) if a.output_path else None
    title = f"Compare {Path(a.old_path).name} with {Path(a.new_path).name}"
    if dest is not None:
        title = f"{'Overwrite' if dest.exists() else 'Create'} {dest.name} ({'redline' if dest.suffix.lower() == '.docx' else 'changes table'})"
    return {"title": title, "details": {"old": a.old_path, "new": a.new_path, "output": a.output_path}}


@tool("compare_documents", tier=1, risk="read", group="diff", classify=_tier, describe=_describe,
      summarize=lambda a: f"Compare {Path(a.old_path).name} → {Path(a.new_path).name}")
def compare_documents(ctx: ToolContext, a: CompareArgs) -> ToolResult:
    """Compare two versions of a contract/policy (.docx/.pdf): returns only added, deleted and modified clauses. Optional redline .docx or .xlsx changes table."""
    old = ctx.path(a.old_path, must_exist=True)
    new = ctx.path(a.new_path, must_exist=True)
    for p in (old, new):
        if p.is_dir() or p.suffix.lower() not in DOC_EXT:
            return ToolResult(False, f"{p.name}: compare works on .docx, .pdf, .txt or .md files")
    dest = None
    if a.output_path:
        dest = ctx.path(a.output_path, for_write=True)
        if dest.suffix.lower() not in OUT_EXT:
            return ToolResult(False, "output_path must end with .docx (redline) or .xlsx (changes table)")
    ctx.progress(f"Reading {old.name}", 0.1)
    old_p = read_paras(ctx, old)
    ctx.progress(f"Reading {new.name}", 0.4)
    new_p = read_paras(ctx, new)
    if not old_p and not new_p:
        return ToolResult(False, "No text found in either document")
    rows = diff_paras(old_p, new_p)
    c = counts(rows)
    changes = [{"type": r["type"], "section": r["section"], "old": _cut(r["old"]), "new": _cut(r["new"])}
               for r in rows if r["type"] != "equal"]
    data: dict = {"old_path": str(old), "new_path": str(new), "counts": c, "changes": changes[:MODEL_CHANGES]}
    if len(changes) > MODEL_CHANGES:
        data["more_changes"] = len(changes) - MODEL_CHANGES
    summary = (f"{new.name} vs {old.name}: {c['added']} added, {c['deleted']} deleted, {c['modified']} modified "
               f"({c['unchanged']} unchanged)")
    if not changes:
        summary = f"{new.name} and {old.name} have the same text ({c['unchanged']} paragraphs)"
    outputs: list[str] = []
    op_id = None
    if dest is not None:
        from tools.word import _write_output

        ctx.progress(f"Writing {dest.name}", 0.8)
        if dest.suffix.lower() == ".docx":
            from core import brand

            template, _ = brand.file_for(ctx.settings, "word_template_path")
            writer = lambda: write_redline(dest, rows, old.name, new.name, template)  # noqa: E731
        else:
            writer = lambda: write_variance(dest, rows)  # noqa: E731
        op_id, existed = _write_output(ctx, "compare_documents", dest, {"output_path": str(dest)}, writer)
        outputs = [str(dest)]
        data["output_path"] = str(dest)
        summary += f". {'Overwrote' if existed else 'Saved'} {dest.name}"
    return ToolResult(True, summary, data=data, preview=preview(rows, str(old), str(new)), op_id=op_id,
                      outputs=outputs)
