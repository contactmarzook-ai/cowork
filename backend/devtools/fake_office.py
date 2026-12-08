"""Simulated Office object models (Excel, PowerPoint, Word, Outlook) for tests, demos and screenshots.

These implement just the COM surface that tools/office_live.py and tools/outlook.py use. They are only
activated explicitly — by tests, or by COWORK_DEMO_OFFICE=1 / COWORK_DEMO_OUTLOOK=1 in dev/demo runs.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

_REF = re.compile(r"(\$?)([A-Z]{1,3})(\$?)(\d+)")


def _cn(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


def _cl(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _parse(addr: str) -> tuple[int, int, int, int]:
    parts = addr.replace("$", "").upper().split(":")
    m1, m2 = _REF.match(parts[0]), _REF.match(parts[-1])
    r1, c1, r2, c2 = int(m1.group(4)), _cn(m1.group(2)), int(m2.group(4)), _cn(m2.group(2))
    return min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2)


class _Count:
    def __init__(self, n: int, autofit=None):
        self.Count = n
        self._autofit = autofit

    def AutoFit(self):
        if self._autofit:
            self._autofit()


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------
class _Font:
    def __init__(self, rng: "XRange"):
        object.__setattr__(self, "_rng", rng)

    def __setattr__(self, k, v):
        self._rng._fmt(f"font.{k}", v)

    def __getattr__(self, k):
        return self._rng._getfmt(f"font.{k}")


class _Interior:
    def __init__(self, rng: "XRange"):
        object.__setattr__(self, "_rng", rng)

    def __setattr__(self, k, v):
        self._rng._fmt(f"interior.{k}", v)

    def __getattr__(self, k):
        return self._rng._getfmt(f"interior.{k}")


class XRange:
    def __init__(self, ws: "XSheet", r1: int, c1: int, r2: int, c2: int):
        self.ws, self.r1, self.c1, self.r2, self.c2 = ws, r1, c1, r2, c2

    def _cells(self):
        for r in range(self.r1, self.r2 + 1):
            for c in range(self.c1, self.c2 + 1):
                yield r, c

    def _fmt(self, key, v):
        for rc in self._cells():
            self.ws.fmt.setdefault(rc, {})[key] = v

    def _getfmt(self, key):
        return self.ws.fmt.get((self.r1, self.c1), {}).get(key)

    @property
    def Address(self):
        a = f"${_cl(self.c1)}${self.r1}"
        return a if (self.r1, self.c1) == (self.r2, self.c2) else a + f":${_cl(self.c2)}${self.r2}"

    @property
    def Row(self):
        return self.r1

    @property
    def Column(self):
        return self.c1

    @property
    def Rows(self):
        return _Count(self.r2 - self.r1 + 1)

    @property
    def Columns(self):
        return _Count(self.c2 - self.c1 + 1, autofit=lambda: self.ws.autofit.append(self.Address))

    @property
    def Font(self):
        return _Font(self)

    @property
    def Interior(self):
        return _Interior(self)

    @property
    def NumberFormat(self):
        return self._getfmt("number_format")

    @NumberFormat.setter
    def NumberFormat(self, v):
        self._fmt("number_format", v)

    def _grid(self, fn):
        rows = tuple(tuple(fn(r, c) for c in range(self.c1, self.c2 + 1)) for r in range(self.r1, self.r2 + 1))
        return rows[0][0] if (self.r1, self.c1) == (self.r2, self.c2) else rows

    @property
    def Value(self):
        return self._grid(lambda r, c: self.ws.value(r, c))

    @Value.setter
    def Value(self, v):
        rows = v if isinstance(v, (tuple, list)) else ((v,),)
        for i, row in enumerate(rows):
            row = row if isinstance(row, (tuple, list)) else (row,)
            for j, x in enumerate(row):
                self.ws.set(self.r1 + i, self.c1 + j, x)

    @property
    def Formula(self):
        return self._grid(lambda r, c: self.ws.cells.get((r, c), ""))

    @Formula.setter
    def Formula(self, f):
        if isinstance(f, (tuple, list)):
            self.Value = f
            return
        for r, c in self._cells():  # relative fill, like typing a formula into a selected range
            dr, dc = r - self.r1, c - self.c1

            def shift(m):
                col = m.group(2) if m.group(1) else _cl(_cn(m.group(2)) + dc)
                row = m.group(4) if m.group(3) else str(int(m.group(4)) + dr)
                return f"{m.group(1)}{col}{m.group(3)}{row}"

            self.ws.set(r, c, _REF.sub(shift, f) if isinstance(f, str) and f.startswith("=") else f)

    @property
    def HasFormula(self):
        flags = {isinstance(self.ws.cells.get(rc), str) and str(self.ws.cells.get(rc)).startswith("=")
                 for rc in self._cells()}
        return None if len(flags) > 1 else flags.pop()

    def ClearContents(self):
        for rc in self._cells():
            self.ws.cells.pop(rc, None)


class XSheet:
    def __init__(self, wb: "XWorkbook", name: str, rows: list[list[Any]] | None = None):
        self.wb, self.Name = wb, name
        self.cells: dict[tuple[int, int], Any] = {}
        self.fmt: dict[tuple[int, int], dict] = {}
        self.autofit: list[str] = []
        for i, row in enumerate(rows or [], start=1):
            for j, v in enumerate(row, start=1):
                if v is not None:
                    self.cells[(i, j)] = v

    def set(self, r, c, v):
        if v is None or v == "":
            self.cells.pop((r, c), None)
        else:
            self.cells[(r, c)] = v
        self.wb.Saved = False

    def value(self, r, c):
        v = self.cells.get((r, c))
        if isinstance(v, str) and v.startswith("="):
            return self._eval(v[1:])
        return v

    def _eval(self, expr: str):
        m = re.fullmatch(r"SUM\(([A-Z]+\d+):([A-Z]+\d+)\)", expr.replace("$", "").upper())
        if m:
            r1, c1, r2, c2 = _parse(f"{m.group(1)}:{m.group(2)}")
            return sum(v for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)
                       if isinstance(v := self.value(r, c), (int, float)) and not isinstance(v, bool))
        m = re.fullmatch(r"([A-Z]+\d+)\s*([-+*/])\s*([A-Z]+\d+)", expr.replace("$", "").upper())
        if m:
            a = self.value(*_parse(m.group(1))[:2])
            b = self.value(*_parse(m.group(3))[:2])
            try:
                return {"+": a + b, "-": a - b, "*": a * b, "/": a / b}[m.group(2)]
            except Exception:
                return "#VALUE!"
        return "=" + expr

    @property
    def UsedRange(self):
        if not self.cells:
            return XRange(self, 1, 1, 1, 1)
        rs = [r for r, _ in self.cells]
        cs = [c for _, c in self.cells]
        return XRange(self, min(rs), min(cs), max(rs), max(cs))

    def Range(self, addr: str):
        return XRange(self, *_parse(addr))

    def Cells(self, r, c):
        return XRange(self, r, c, r, c)


class _Sheets:
    def __init__(self, wb):
        self.wb = wb
        self.items: list[XSheet] = []

    def __call__(self, key):
        if isinstance(key, int):
            return self.items[key - 1]
        for s in self.items:
            if s.Name.lower() == str(key).lower():
                return s
        raise KeyError(key)

    @property
    def Count(self):
        return len(self.items)

    def Add(self, After=None):
        s = XSheet(self.wb, f"Sheet{len(self.items) + 1}")
        idx = self.items.index(After) + 1 if After in self.items else len(self.items)
        self.items.insert(idx, s)
        return s


class XWorkbook:
    def __init__(self, name: str, sheets: dict[str, list[list[Any]]], path: str = ""):
        self.Name = name
        self.Path = path
        self.FullName = str(Path(path) / name) if path else name
        self.Saved = True
        self.saved_count = 0
        self.Worksheets = _Sheets(self)
        for n, rows in sheets.items():
            self.Worksheets.items.append(XSheet(self, n, rows))
        self.active = self.Worksheets.items[0]

    def SaveCopyAs(self, path: str):
        import openpyxl

        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for s in self.Worksheets.items:
            ws = wb.create_sheet(s.Name)
            for (r, c), v in s.cells.items():
                ws.cell(r, c, v)
        wb.save(path)

    def Save(self):
        self.Saved = True
        self.saved_count += 1


class FakeExcel:
    def __init__(self, workbook: XWorkbook | None):
        self.ActiveWorkbook = workbook
        self._sel = "A1"

    @property
    def ActiveSheet(self):
        return self.ActiveWorkbook.active if self.ActiveWorkbook else None

    @property
    def Selection(self):
        return self.ActiveSheet.Range(self._sel) if self.ActiveWorkbook else None

    def select(self, addr: str):
        self._sel = addr


# ---------------------------------------------------------------------------
# PowerPoint
# ---------------------------------------------------------------------------
class _PPara:
    def __init__(self, tr: "PTextRange", i: int):
        self.tr, self.i = tr, i

    @property
    def Text(self):
        return self.tr.paras[self.i][0] + "\r"

    @property
    def IndentLevel(self):
        return self.tr.paras[self.i][1] + 1

    @IndentLevel.setter
    def IndentLevel(self, v):
        t, _ = self.tr.paras[self.i]
        self.tr.paras[self.i] = (t, int(v) - 1)


class PTextRange:
    def __init__(self, text: str = ""):
        self.paras: list[tuple[str, int]] = []
        self.Text = text
        self.Font = type("F", (), {"Name": "Arial", "Size": 18})()

    @property
    def Text(self):
        return "\r".join(t for t, _ in self.paras)

    @Text.setter
    def Text(self, v):
        self.paras = [(p, 0) for p in str(v).replace("\n", "\r").split("\r")] if v else []

    def Paragraphs(self, i: int | None = None):
        if i is None:
            return _Count(len(self.paras))
        return _PPara(self, i - 1)


class PShape:
    def __init__(self, kind: int | None, text: str = "", table: list[list[str]] | None = None):
        self.PlaceholderFormat = type("PF", (), {"Type": kind})() if kind else None
        self.HasTextFrame = table is None
        self.HasTable = table is not None
        self.TextFrame = type("TF", (), {"TextRange": PTextRange(text)})()
        if table is not None:
            cells = [[type("C", (), {"Shape": type("S", (), {"TextFrame": type("TF", (), {"TextRange": PTextRange(v)})()})()})()
                      for v in row] for row in table]
            self.Table = type("T", (), {"Rows": _Count(len(table)), "Columns": _Count(len(table[0])),
                                        "Cell": lambda _s, r, c: cells[r - 1][c - 1]})()


class _PShapes:
    def __init__(self, shapes: list[PShape]):
        self.items = shapes

    @property
    def Count(self):
        return len(self.items)

    def Item(self, i):
        return self.items[i - 1]

    def AddTextbox(self, *_a):
        s = PShape(None)
        self.items.append(s)
        return s


class PSlide:
    def __init__(self, pres: "PPresentation", title: str, bullets: list[str] | None = None,
                 table: list[list[str]] | None = None, notes: str = ""):
        self.pres = pres
        shapes = [PShape(1, title)]
        if bullets is not None:
            shapes.append(PShape(2, "\r".join(bullets)))
        if table is not None:
            shapes.append(PShape(None, table=table))
        self.Shapes = _PShapes(shapes)
        notes_shape = PShape(2, notes)
        self.NotesPage = type("NP", (), {"Shapes": type("NS", (), {"Placeholders": lambda _s, i: notes_shape})()})()

    @property
    def SlideIndex(self):
        return self.pres.slides.index(self) + 1


class _Slides:
    def __init__(self, pres):
        self.pres = pres

    def __call__(self, i):
        return self.pres.slides[i - 1]

    @property
    def Count(self):
        return len(self.pres.slides)

    def Add(self, index, layout):
        s = PSlide(self.pres, "", [])
        self.pres.slides.insert(index - 1, s)
        return s


class PPresentation:
    def __init__(self, name: str, slides: list[dict], path: str = ""):
        self.Name, self.Path = name, path
        self.FullName = str(Path(path) / name) if path else name
        self.slides = [PSlide(self, **s) for s in slides]
        self.Slides = _Slides(self)
        self.saved_count = 0

    def SaveCopyAs(self, path: str):
        from pptx import Presentation

        prs = Presentation()
        for s in self.slides:
            sl = prs.slides.add_slide(prs.slide_layouts[1])
            sl.shapes.title.text = s.Shapes.Item(1).TextFrame.TextRange.Text
        prs.save(path)

    def Save(self):
        self.saved_count += 1


class FakePowerPoint:
    def __init__(self, pres: PPresentation | None, slide: int = 1):
        self._pres = pres
        self._slide = slide
        self.Presentations = _Count(1 if pres else 0)
        app = self

        class _View:
            @property
            def Slide(self):
                return app._pres.slides[app._slide - 1]

        self.ActiveWindow = type("W", (), {"View": _View()})()

    @property
    def ActivePresentation(self):
        return self._pres


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------
class WRange:
    def __init__(self, doc: "WDocument", start: int, end: int):
        self.doc, self.Start, self.End = doc, start, end

    @property
    def Text(self):
        return self.doc.text[self.Start:self.End]

    @Text.setter
    def Text(self, v):
        self.doc.text = self.doc.text[:self.Start] + v + self.doc.text[self.End:]
        self.End = self.Start + len(v)

    def InsertAfter(self, s: str):
        self.doc.text = self.doc.text[:self.End] + s + self.doc.text[self.End:]
        self.doc._shift(self.End, len(s))
        self.End += len(s)

    @property
    def Style(self):
        return self.doc.style_at(self.Start)

    @Style.setter
    def Style(self, v):
        self.doc.styles.append((self.Start, self.End, v))

    @property
    def Bold(self):
        return any(s <= self.Start and self.End <= e for s, e in self.doc.bold)

    @Bold.setter
    def Bold(self, v):
        if v:
            self.doc.bold.append((self.Start, self.End))


class _WPara:
    def __init__(self, doc, start, end):
        self.Range = WRange(doc, start, end)
        st = doc.style_at(start)
        self.OutlineLevel = {-2: 1, -3: 2, -4: 3}.get(st, 10)


class _WParas:
    def __init__(self, doc):
        self.doc = doc

    def _spans(self):
        out, pos = [], 0
        for part in self.doc.text.split("\r"):
            out.append((pos, pos + len(part) + 1))
            pos += len(part) + 1
        return out[:-1] if self.doc.text.endswith("\r") else out

    @property
    def Count(self):
        return len(self._spans())

    def Item(self, i):
        s, e = self._spans()[i - 1]
        return _WPara(self.doc, s, e)


class WDocument:
    def __init__(self, name: str, paragraphs: list[str], path: str = ""):
        self.Name, self.Path = name, path
        self.FullName = str(Path(path) / name) if path else name
        self.text = "".join(p + "\r" for p in paragraphs)
        self.styles: list[tuple[int, int, int]] = []
        self.bold: list[tuple[int, int]] = []
        self.tables: list[dict] = []
        self.Saved = True
        self.saved_count = 0
        self.Paragraphs = _WParas(self)
        doc = self

        class _Tables:
            def Add(self, rng, rows, cols):
                cells = {(r, c): WRangeText() for r in range(1, rows + 1) for c in range(1, cols + 1)}
                t = type("Tbl", (), {})()
                t.cells = cells
                t.Cell = lambda r, c: type("Cell", (), {"Range": cells[(r, c)]})()
                t.Borders = type("B", (), {"Enable": False})()
                t.Rows = lambda i: type("Row", (), {"Range": type("RR", (), {"Bold": False})()})()
                t.at = rng.Start
                doc.tables.append(t)
                return t

        self.Tables = _Tables()

    def _shift(self, at: int, n: int):
        self.styles = [(s + n if s >= at else s, e + n if e >= at else e, v) for s, e, v in self.styles]

    def style_at(self, pos: int):
        hit = -1
        for s, e, v in self.styles:
            if s <= pos < max(e, s + 1):
                hit = v
        return hit

    @property
    def Content(self):
        return WRange(self, 0, len(self.text))

    def Range(self, s, e):
        return WRange(self, s, e)

    def Styles(self, i):
        return i

    def Save(self):
        self.saved_count += 1
        self.Saved = True


class WRangeText:
    def __init__(self):
        self.Text = ""


class FakeWord:
    def __init__(self, doc: WDocument | None, cursor: int = 0, sel_end: int | None = None):
        self.ActiveDocument = doc
        self._start, self._end = cursor, cursor if sel_end is None else sel_end
        app = self

        class _Sel:
            @property
            def Start(self):
                return app._start

            @property
            def End(self):
                return app._end

            @property
            def Text(self):
                return app.ActiveDocument.text[app._start:app._end]

            @property
            def Range(self):
                return WRange(app.ActiveDocument, app._start, app._end)

        self.Selection = _Sel()


# ---------------------------------------------------------------------------
# Outlook (compose window for live mode + a mail store for demos)
# ---------------------------------------------------------------------------
class _Recipients:
    def __init__(self):
        self.items = []

    def Add(self, addr):
        r = type("R", (), {"Address": addr, "Type": 1})()
        self.items.append(r)
        return r

    def ResolveAll(self):
        return True

    @property
    def Count(self):
        return len(self.items)


class FakeMailItem:
    Class = 43
    _n = 0

    def __init__(self, store=None, subject="", body="", html_body="", sent=False):
        FakeMailItem._n += 1
        self.EntryID = f"DEMO{FakeMailItem._n}"
        self.Subject, self.Body, self.HTMLBody, self.Sent = subject, body, html_body, sent
        self.To = self.CC = ""
        self.Recipients = _Recipients()
        self.Attachments = _Attachments()
        self.ReceivedTime = datetime.now()
        self.store = store
        self.saved = self.sent = False
        if store is not None:
            store.items[self.EntryID] = self

    def Save(self):
        self.saved = True
        if self.store is not None:
            self.store.drafts.append(self)

    def Send(self):
        self.sent = self.Sent = True

    def Delete(self):
        if self.store is not None:
            self.store.items.pop(self.EntryID, None)


class _Attachments:
    def __init__(self):
        self.items = []

    @property
    def Count(self):
        return len(self.items)

    def Add(self, path):
        self.items.append(type("A", (), {"FileName": Path(str(path)).name})())

    def Item(self, i):
        return self.items[i - 1]


class FakeOutlookStore:
    def __init__(self):
        self.items: dict[str, Any] = {}
        self.drafts: list[Any] = []
        self.CurrentProfileName = "Outlook"
        self.DefaultStore = type("S", (), {"DisplayName": "you@example.com"})()

    def GetItemFromID(self, eid):
        return self.items[eid]

    def GetDefaultFolder(self, n):
        raise RuntimeError("folder not available in the simulated Outlook")


class FakeOutlook:
    def __init__(self, compose: FakeMailItem | None = None):
        self.ns = FakeOutlookStore()
        self._compose = compose

    def GetNamespace(self, _):
        return self.ns

    def CreateItem(self, kind):
        return FakeMailItem(self.ns)

    def ActiveInspector(self):
        if self._compose is None:
            return None
        return type("I", (), {"CurrentItem": self._compose})()

    def ActiveExplorer(self):
        return type("E", (), {"Selection": _Count(0)})()


# ---------------------------------------------------------------------------
# a ready-made demo desktop
# ---------------------------------------------------------------------------
def demo_desktop(folder: Path | None = None) -> dict[str, Any]:
    """Excel with a sales tracker, PowerPoint with a 3-slide deck, Word with a memo, Outlook composing a reply."""
    path = str(folder) if folder else ""
    wb = XWorkbook("Q3_Tracker.xlsx", {"Sheet1": [
        ["Region", "Owner", "Target", "Actual", "Status"],
        ["North", "Priya", 400000, 362000, "On track"],
        ["South", "Ravi", 350000, 341250, "On track"],
        ["East", "Anil", 200000, 148000, "Overdue"],
        ["West", "Meera", 250000, 255000, "Done"],
    ]}, path)
    xl = FakeExcel(wb)
    xl.select("A2:E5")
    pres = PPresentation("PitchDeck.pptx", [
        {"title": "Q3 Review", "bullets": ["Finance Ops"]},
        {"title": "Highlights", "bullets": ["Invoices cleared", "Budget approved"], "notes": ""},
        {"title": "Next steps", "bullets": ["Collections push in East"]},
        {"title": "Regional numbers", "bullets": ["North 90%", "South 97%", "East 74%", "West 102%"]},
    ], path)
    pp = FakePowerPoint(pres, slide=4)
    doc = WDocument("Board_Memo.docx", ["Board memo", "Summary of the quarter.", "Next steps"], path)
    wd = FakeWord(doc, cursor=len("Board memo\rSummary of the quarter.\r"))
    ol = FakeOutlook(FakeMailItem(None, subject="RE: Q3 numbers", body="Thanks — see below.\r\n"))
    return {"Excel.Application": xl, "PowerPoint.Application": pp, "Word.Application": wd,
            "Outlook.Application": ol}


def make_get_active(apps: dict[str, Any]):
    def get_active(progid: str):
        if progid not in apps or apps[progid] is None:
            raise OSError("Operation unavailable")  # what GetActiveObject raises when the app isn't running
        return apps[progid]

    return get_active
