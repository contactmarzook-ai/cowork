"""Run the quality test set against the current model and score it (SPEC §35.4).

Each task runs in its own folder inside a throw-away workspace. Every step is approved automatically (Tier 2 without
asking; Tier 3 approvals and plan previews are answered "approve"/"run") because nothing outside that folder can be
touched. The report scores each check, task, category and the whole set, with the model, release and RAM.
"""
from __future__ import annotations

import fnmatch
import hashlib
import html
import json
import platform
import shutil
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

from quality.tasks import CATEGORIES, TASKS, Task, build

MAX_ROUNDS = 8  # approvals / plan reviews answered per task


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _fmt(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip().lower()


def _sheet_values(path: Path, sheet: str | None = None) -> list[list[Any]]:
    if path.suffix.lower() == ".csv":
        import csv

        with open(path, encoding="utf-8-sig", newline="") as f:
            return [r for r in csv.reader(f)]
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=False)
    ws = wb[sheet] if sheet else _result_sheet(wb)
    return [list(r) for r in ws.iter_rows(values_only=True)]


def _result_sheet(wb):
    """The sheet a tool wrote: 'Result' if present, else the last non-empty one."""
    if "Result" in wb.sheetnames:
        return wb["Result"]
    return wb.worksheets[-1]


def _data_rows(rows: list[list[Any]]) -> list[list[Any]]:
    return [r for r in rows[1:] if any(c not in (None, "") for c in r)]


def _docx_text(path: Path) -> str:
    import docx

    d = docx.Document(str(path))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text for c in row.cells))
    return "\n".join(parts)


def _pptx_text(path: Path, notes: bool = False) -> tuple[int, str]:
    from pptx import Presentation

    prs = Presentation(str(path))
    parts = []
    for s in prs.slides:
        for sh in s.shapes:
            if sh.has_text_frame:
                parts.append(sh.text_frame.text)
            if getattr(sh, "has_table", False) and sh.has_table:
                parts += [c.text for r in sh.table.rows for c in r.cells]
        if notes and s.has_notes_slide:
            parts.append(s.notes_slide.notes_text_frame.text)
    return len(prs.slides), "\n".join(parts)


def _pdf_text(path: Path) -> str:
    import pdfplumber

    with pdfplumber.open(str(path)) as pdf:
        return "\n".join(p.extract_text() or "" for p in pdf.pages)


def check_one(c: dict, folder: Path, answer: str, tools: list[str], before: dict[str, str]) -> tuple[bool, str]:
    """(passed, detail) for one check."""
    kind = c["type"]
    p = folder / c["path"] if "path" in c else None
    try:
        if kind == "answer_contains":
            ok = any(str(x).lower() in answer.lower() for x in c["any"])
            return ok, "" if ok else f"answer lacks any of {c['any']}"
        if kind == "tool_used":
            return c["name"] in tools, "" if c["name"] in tools else f"{c['name']} not used"
        if kind == "glob":
            ok = bool(list(folder.glob(c["pattern"])))
            return ok, "" if ok else f"nothing matches {c['pattern']}"
        if kind == "not_exists":
            return not p.exists(), "" if not p.exists() else f"{c['path']} still exists"
        if kind == "unchanged":
            ok = p.exists() and _sha(p) == before.get(c["path"])
            return ok, "" if ok else f"{c['path']} was changed or removed"
        if not p.exists():
            return False, f"{c['path']} was not created"
        if kind == "xlsx_rows":
            n = len(_data_rows(_sheet_values(p, c.get("sheet"))))
            ok = n >= c["rows"] if c.get("at_least") else n == c["rows"]
            return ok, "" if ok else f"{n} data rows, expected {c['rows']}"
        if kind == "xlsx_contains":
            cells = {_fmt(v) for r in _sheet_values(p, c.get("sheet")) for v in r if v is not None}
            missing = [v for v in c["values"] if _fmt(v) not in cells]
            return not missing, "" if not missing else f"missing {missing}"
        if kind == "xlsx_cell":
            rows = _sheet_values(p, c.get("sheet"))
            col = [_fmt(h) for h in rows[0]].index(_fmt(c["column"]))
            got = rows[c["row"] - 1][col]
            return _fmt(got) == _fmt(c["value"]), "" if _fmt(got) == _fmt(c["value"]) else f"{c['column']} row {c['row']} = {got!r}"
        if kind == "xlsx_sheet":
            from openpyxl import load_workbook

            ok = c["sheet"] in load_workbook(p, read_only=True).sheetnames
            return ok, "" if ok else f"no sheet {c['sheet']}"
        if kind == "xlsx_formula":
            rows = _sheet_values(p, c["sheet"])
            ok = any(isinstance(v, str) and v.startswith("=") for r in rows for v in r)
            return ok, "" if ok else "no formulas"
        if kind in ("docx_contains", "docx_not_contains"):
            text = _docx_text(p).lower()
            hits = [t for t in c["text"] if t.lower() in text]
            if kind == "docx_contains":
                miss = [t for t in c["text"] if t not in hits]
                return not miss, "" if not miss else f"missing {miss}"
            return not hits, "" if not hits else f"still contains {hits}"
        if kind == "text_contains":
            text = p.read_text(encoding="utf-8", errors="replace").lower()
            miss = [t for t in c["text"] if t.lower() not in text]
            return not miss, "" if not miss else f"missing {miss}"
        if kind == "pdf_contains":
            text = _pdf_text(p).lower()
            miss = [t for t in c["text"] if t.lower() not in text]
            return not miss, "" if not miss else f"missing {miss}"
        if kind == "pptx_slides":
            n, _ = _pptx_text(p)
            return n >= c["min"], "" if n >= c["min"] else f"{n} slides"
        if kind == "pptx_contains":
            _, text = _pptx_text(p, c.get("notes", False))
            miss = [t for t in c["text"] if t.lower() not in text.lower()]
            return not miss, "" if not miss else f"missing {miss}"
        if kind == "zip_member":
            with zipfile.ZipFile(p) as z:
                ok = any(fnmatch.fnmatch(n, c["name"]) for n in z.namelist())
            return ok, "" if ok else f"no {c['name']} inside"
        if kind == "zip_text":
            with zipfile.ZipFile(p) as z:
                text = z.read(c["name"]).decode("utf-8", "replace")
            miss = [t for t in c["text"] if t not in text]
            return not miss, "" if not miss else f"missing {miss}"
    except Exception as e:  # a broken output file fails the check, not the run
        return False, f"{e.__class__.__name__}: {e}"[:200]
    return False, f"unknown check {kind}"


# ---------------------------------------------------------------------------
# running
# ---------------------------------------------------------------------------
def _events(stream) -> list[tuple[str, dict]]:
    from core.scheduler import parse_sse

    out = []
    for chunk in stream:
        out += parse_sse(chunk)
    return out


def run_task(agent, task: Task, root: Path) -> dict:
    folder = root / task.id
    build(task, folder)
    before = {str(p.relative_to(folder)): _sha(p) for p in folder.rglob("*") if p.is_file()}
    prompt = task.prompt.replace("{dir}", str(folder))
    t0 = time.time()
    tid = agent.create_thread(f"Quality: {task.title}")["thread_id"]
    answer, tools, error = "", [], None
    try:
        events = _events(agent.stream_chat(tid, prompt, auto_tier2=True, copy_first=False))
        for _ in range(MAX_ROUNDS):
            tools += [d.get("tool") for e, d in events if e == "tool.call"]
            final = [d.get("text", "") for e, d in events if e == "message.final"]
            if final:
                answer = final[-1]
            errs = [d.get("message") for e, d in events if e == "error"]
            if errs:
                error = errs[-1]
            appr = next((d for e, d in events if e == "approval.required"), None)
            review = next((d for e, d in events if e == "plan.review"), None)
            if appr:
                # golden tasks run on scratch copies of their fixtures and check those files, so they edit in place
                originals = {a["call_id"]: "original" for a in appr.get("actions") or []
                             if a.get("file_choice") and a.get("call_id")}
                events = _events(agent.stream_approve(tid, appr["approval_id"], "approve", file_choices=originals))
            elif review:
                events = _events(agent.stream_plan_decision(tid, review["review_id"], "run"))
            else:
                break
    except Exception as e:
        error = f"{e.__class__.__name__}: {e}"
    seconds = round(time.time() - t0, 1)
    results = []
    for c in task.checks:
        ok, detail = check_one(c, folder, answer, tools, before)
        results.append({"check": c["type"], "target": c.get("path") or c.get("pattern") or c.get("name") or "",
                        "ok": ok, "detail": detail})
    passed = all(r["ok"] for r in results)
    return {"id": task.id, "category": task.category, "title": task.title, "passed": passed,
            "score": round(sum(r["ok"] for r in results) / max(1, len(results)), 3), "checks": results,
            "answer": answer[:600], "tools": tools, "error": error, "seconds": seconds}


def select(tasks: list[Task], ids: list[str] | None = None, categories: list[str] | None = None) -> list[Task]:
    out = tasks
    if ids:
        out = [t for t in out if t.id in ids]
    if categories:
        out = [t for t in out if t.category in categories]
    return out


def ram_gb() -> float:
    import psutil

    return round(psutil.virtual_memory().total / 1024 ** 3, 1)


def run_suite(agent, settings, *, ids: list[str] | None = None, categories: list[str] | None = None,
              model: str | None = None, release: str = "", workdir: Path | None = None,
              progress: Callable[[int, int, str], None] | None = None,
              cancel: threading.Event | None = None) -> dict:
    """Run the selected tasks in a throw-away workspace that is approved only for the run."""
    tasks = select(TASKS, ids, categories)
    root = Path(workdir or tempfile.mkdtemp(prefix="stardesk-quality-"))
    root.mkdir(parents=True, exist_ok=True)
    ws = settings.add_workspace(str(root.resolve()), "Quality test set", "local")
    started = time.time()
    results = []
    try:
        for i, t in enumerate(tasks):
            if cancel is not None and cancel.is_set():
                break
            if progress:
                progress(i, len(tasks), t.title)
            results.append(run_task(agent, t, root))
    finally:
        settings.remove_workspace(ws["id"])
        if workdir is None:
            shutil.rmtree(root, ignore_errors=True)
    return summarise(results, model=model, release=release, seconds=round(time.time() - started, 1),
                     total=len(tasks))


def summarise(results: list[dict], *, model: str | None, release: str, seconds: float, total: int) -> dict:
    cats = {}
    for c, label in CATEGORIES.items():
        rs = [r for r in results if r["category"] == c]
        if rs:
            cats[c] = {"label": label, "tasks": len(rs), "passed": sum(r["passed"] for r in rs),
                       "score": round(100 * sum(r["passed"] for r in rs) / len(rs), 1)}
    passed = sum(r["passed"] for r in results)
    from security.backup import now_iso

    return {"created": now_iso(), "model": model, "release": release, "ram_gb": ram_gb(),
            "machine": platform.platform(terse=True), "tasks": total, "ran": len(results), "passed": passed,
            "score": round(100 * passed / max(1, len(results)), 1), "seconds": seconds, "categories": cats,
            "results": results}


def write_report(report: dict, out: Path) -> tuple[Path, Path]:
    """report.json + report.html next to each other (``out`` without extension)."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    jpath, hpath = out.with_suffix(".json"), out.with_suffix(".html")
    jpath.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    e = html.escape
    rows = "".join(
        f"<tr class='{'ok' if r['passed'] else 'bad'}'><td>{e(CATEGORIES[r['category']])}</td><td>{e(r['title'])}</td>"
        f"<td>{'✓' if r['passed'] else '✗'}</td><td>{r['seconds']}s</td><td>"
        + e("; ".join(f"{c['check']} {c['target']}: {c['detail']}" for c in r["checks"] if not c["ok"])
            or (r["error"] or "")) + "</td></tr>" for r in report["results"])
    cats = "".join(f"<li>{e(v['label'])}: <b>{v['score']}%</b> ({v['passed']}/{v['tasks']})</li>"
                   for v in report["categories"].values())
    hpath.write_text(
        "<!doctype html><meta charset='utf-8'><title>Star Desk quality report</title><style>"
        "body{font:14px system-ui,sans-serif;margin:2rem;color:#1f2937}table{border-collapse:collapse;width:100%}"
        "td,th{border-bottom:1px solid #e5e7eb;padding:.35rem .5rem;text-align:left;vertical-align:top}"
        "tr.bad td:nth-child(3){color:#b91c1c}tr.ok td:nth-child(3){color:#047857}h1{font-size:1.4rem}"
        ".score{font-size:2rem;font-weight:600}</style>"
        f"<h1>Star Desk quality report</h1><p class='score'>{report['score']}%</p>"
        f"<p>{report['passed']} of {report['ran']} tasks passed · model {e(str(report['model']))} · release "
        f"{e(report['release'])} · {report['ram_gb']} GB RAM · {report['seconds']} s · {e(report['created'])}</p>"
        f"<ul>{cats}</ul><table><tr><th>Category</th><th>Task</th><th>Result</th><th>Time</th><th>Failed checks</th></tr>"
        f"{rows}</table>", encoding="utf-8")
    return jpath, hpath


# ---------------------------------------------------------------------------
# model recommendation by RAM
# ---------------------------------------------------------------------------
HEADROOM_GB = 4  # Windows, Office and the browser keep running next to the model


def recommend(ram: float | None = None, catalog: list[dict] | None = None) -> dict:
    from llm.models import load_catalog

    ram = ram_gb() if ram is None else ram
    cat = catalog if catalog is not None else load_catalog()
    fits = [m for m in cat if m.get("min_ram_gb", 0) <= ram]
    best = max(fits, key=lambda m: (m.get("size_bytes", 0), m.get("recommended", False)), default=None)
    if best is None:
        smallest = min(cat, key=lambda m: m.get("min_ram_gb", 99), default=None)
        return {"ram_gb": ram, "model": smallest, "fits": False,
                "note": f"{ram:g} GB RAM is below what the smallest model needs; expect slow answers, or use online "
                        "mode."}
    spare = ram - best["size_bytes"] / 1024 ** 3 - HEADROOM_GB
    note = (f"Best fit for {ram:g} GB RAM." + (" Leaves room for parallel helpers." if spare >= 4 else "")
            + (" For better answers on big documents, online mode helps." if best.get("min_ram_gb", 0) < 16 else ""))
    return {"ram_gb": ram, "model": best, "fits": True, "note": note,
            "alternatives": [m["id"] for m in fits if m is not best]}


__all__ = ["run_suite", "run_task", "check_one", "write_report", "recommend", "summarise", "select"]
