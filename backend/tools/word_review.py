"""Word review mode (SPEC §32.3): real tracked changes (w:del / w:ins) and comments on an existing document,
so the user accepts or rejects each change in Word (Review → Accept/Reject)."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from tools.base import ToolContext, ToolResult, tool

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"


def _w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


class ReviewChange(BaseModel):
    find: str = Field(..., min_length=1, description="Exact text in one paragraph")
    replace: Optional[str] = Field(None, description="New text as a tracked change ('' deletes); omit to only comment")
    comment: Optional[str] = None


class ReviewArgs(BaseModel):
    path: str = Field(..., description="Existing .docx to review")
    changes: list[ReviewChange] = Field(..., min_length=1, max_length=100)
    output_path: Optional[str] = Field(None, description="Default: '<name> (reviewed).docx'")


def _default_out(p: Path) -> Path:
    return p.with_name(f"{p.stem} (reviewed){p.suffix}")


def _review_tier(ctx: ToolContext, a: ReviewArgs) -> tuple[int, str]:
    src = ctx.path(a.path)
    out = ctx.path(a.output_path) if a.output_path else _default_out(src)
    return (3, "overwrite") if out.exists() else (2, "create")


def _all_paragraphs(doc):
    def walk(container):
        for p in container.paragraphs:
            yield p
        for t in getattr(container, "tables", []):
            for row in t.rows:
                for cell in row.cells:
                    yield from walk(cell)

    yield from walk(doc)


def _text_only(r) -> bool:
    return all(child.tag in (_w("rPr"), _w("t")) for child in r)


def _set_text(r, text: str) -> None:
    for t in r.findall(_w("t")):
        r.remove(t)
    t = r.makeelement(_w("t"), {})
    t.text = text
    t.set(f"{{{XML_NS}}}space", "preserve")
    r.append(t)


def _split(r, at: int):
    """Split a text-only run at character offset ``at``; returns the second half (inserted after ``r``)."""
    text = "".join(t.text or "" for t in r.findall(_w("t")))
    second = copy.deepcopy(r)
    _set_text(r, text[:at])
    _set_text(second, text[at:])
    r.addnext(second)
    return second


def _runs(p_el) -> list:
    return [r for r in p_el if r.tag == _w("r")]


def _run_text(r) -> str:
    return "".join(t.text or "" for t in r.iter(_w("t")) if t.getparent() is r) if _text_only(r) else \
        "".join(t.text or "" for t in r.iter(_w("t")))


class Reviewer:
    def __init__(self, doc, author: str):
        self.doc = doc
        self.author = author
        self.date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ids = [int(e.get(_w("id"))) for e in doc.element.body.iter(_w("ins"), _w("del")) if e.get(_w("id"), "").isdigit()]
        self.next_id = max(ids, default=900) + 1

    def _track(self, tag: str):
        el = self.doc.element.body.makeelement(_w(tag), {_w("id"): str(self.next_id), _w("author"): self.author,
                                                         _w("date"): self.date})
        self.next_id += 1
        return el

    def apply(self, ch: ReviewChange) -> str | None:
        """Mark one change; returns None when done or the reason it was not marked."""
        for para in _all_paragraphs(self.doc):
            p_el = para._p
            runs = _runs(p_el)
            texts = [_run_text(r) for r in runs]
            full = "".join(texts)
            i = full.find(ch.find)
            if i < 0:
                continue
            j = i + len(ch.find)
            # split runs so the match starts and ends on run boundaries
            pos = 0
            for r, t in zip(runs, texts):
                start, end = pos, pos + len(t)
                pos = end
                if start < i < end or start < j < end:
                    if not _text_only(r):
                        return "the text spans a field, tab or picture"
                    cut = [c - start for c in (i, j) if start < c < end]
                    cur = r
                    for k, c in enumerate(cut):
                        cur = _split(cur, c - (cut[k - 1] if k else 0))
            runs = _runs(p_el)
            pos, matched = 0, []
            for r in runs:
                t = _run_text(r)
                if pos >= i and pos + len(t) <= j and t:
                    matched.append(r)
                pos += len(t)
            if not matched or "".join(_run_text(r) for r in matched) != ch.find:
                return "the text is split in a way that cannot be marked"
            first, last = matched[0], matched[-1]
            anchor_first, anchor_last = first, last
            if ch.replace is not None and ch.replace != ch.find:
                if not all(_text_only(r) for r in matched):
                    return "the text contains a field, tab or picture"
                rpr = first.find(_w("rPr"))
                d = self._track("del")
                first.addprevious(d)
                for r in matched:
                    for t in r.findall(_w("t")):
                        t.tag = _w("delText")
                    d.append(r)
                anchor_first = anchor_last = d
                if ch.replace:
                    ins = self._track("ins")
                    nr = p_el.makeelement(_w("r"), {})
                    if rpr is not None:
                        nr.append(copy.deepcopy(rpr))
                    _set_text(nr, ch.replace)
                    ins.append(nr)
                    d.addnext(ins)
                    anchor_last = ins
            if ch.comment:
                c = self.doc.comments.add_comment(text=ch.comment, author=self.author, initials="SD")
                cid = str(c.comment_id)
                anchor_first.addprevious(p_el.makeelement(_w("commentRangeStart"), {_w("id"): cid}))
                end = p_el.makeelement(_w("commentRangeEnd"), {_w("id"): cid})
                anchor_last.addnext(end)
                ref_run = p_el.makeelement(_w("r"), {})
                rpr = ref_run.makeelement(_w("rPr"), {})
                rpr.append(rpr.makeelement(_w("rStyle"), {_w("val"): "CommentReference"}))
                ref_run.append(rpr)
                ref_run.append(ref_run.makeelement(_w("commentReference"), {_w("id"): cid}))
                end.addnext(ref_run)
            return None
        return "text not found"


@tool("word_review", tier=2, risk="create", group="word_review", classify=_review_tier,
      summarize=lambda a: f"Review {Path(a.path).name} ({len(a.changes)} change(s))")
def word_review(ctx: ToolContext, a: ReviewArgs) -> ToolResult:
    """Review an existing Word document like a lawyer would: tracked-change redlines (replace/delete text) and
    margin comments, saved to a copy. The user accepts or rejects each change in Word."""
    import docx

    src = ctx.path(a.path, must_exist=True)
    if src.suffix.lower() != ".docx":
        return ToolResult(False, "word_review works on .docx files")
    dest = ctx.path(a.output_path, for_write=True) if a.output_path else ctx.path(str(_default_out(src)),
                                                                                  for_write=True)
    if dest.suffix.lower() != ".docx":
        return ToolResult(False, "output_path must end with .docx")
    author = str(ctx.settings.get("word_review.author", "Star Desk") or "Star Desk")
    doc = docx.Document(str(src))
    rv = Reviewer(doc, author)
    done, skipped = [], []
    for ch in a.changes:
        why = rv.apply(ch)
        kind = "comment" if ch.replace is None else ("delete" if ch.replace == "" else "replace")
        row = {"find": ch.find[:80], "kind": kind + ("+comment" if ch.comment and ch.replace is not None else ""),
               "comment": bool(ch.comment)}
        if why:
            skipped.append({**row, "reason": why})
        else:
            done.append(row)
    if not done:
        return ToolResult(False, "No change could be marked: " + "; ".join(f"'{s['find']}' ({s['reason']})"
                                                                           for s in skipped[:5]),
                          data={"skipped": skipped})
    existed = dest.exists()
    op = ctx.begin_op("word_review", 3 if existed else 2, a.model_dump())
    if existed:
        op.backup(dest, "overwritten")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    doc.save(str(tmp))
    tmp.replace(dest)
    if not existed:
        op.created(dest)
    n_red = sum(1 for d in done if not d["kind"].startswith("comment"))
    n_com = sum(1 for d in done if d["comment"])
    msg = f"Reviewed {src.name} → {dest.name}: {n_red} tracked change(s), {n_com} comment(s)" + \
          (f"; {len(skipped)} not found" if skipped else "")
    from tools.preview import table_preview

    preview = table_preview(["Text", "Change"], [[d["find"], d["kind"]] for d in done], str(dest))
    return ToolResult(True, msg, data={"output": str(dest), "marked": done, "skipped": skipped},
                      outputs=[str(dest)], preview=preview, op_id=op.commit(msg))
