"""Plan → do → check (SPEC §31.1).

The model first writes a short checklist (or a skill supplies its steps), then the graph runs it one step at a time
with a short instruction per step, and after each step a cheap *deterministic* check looks at what the step's tools
reported: failed actions, output files that are missing or do not open, empty workbooks. A failed check makes the
step retry once (optionally on the cloud model), then stop and ask. Everything here is pure functions so it is easy
to test and works the same with small local models.
"""
from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path
from typing import Any, Iterable

MAX_STEPS = 8
EFFECTS = ("read", "create", "overwrite", "move", "delete", "email", "office")
RISKY = {"overwrite", "move", "delete", "email", "office"}
EFFECT_LABEL = {"read": "Reads", "create": "Creates", "overwrite": "Changes", "move": "Moves / renames",
                "delete": "Deletes", "email": "Email", "office": "Edits the open Office file"}

PLAN_SYSTEM = """You plan office tasks for Star Desk, an assistant that works on the user's files with tools.
Break the user's request into a short checklist of 2 to 8 concrete steps that will be carried out one at a time.
Write one line per step, in exactly this format:
<number>. <what to do> | <effect> | <file or target>
<effect> is one of: read, create, overwrite, move, delete, email, office (office = edit the file open in Excel/Word/PowerPoint/Outlook).
Use read for steps that only look at data. Prefer creating new files over changing originals.
If the request is one simple action or a question, reply with exactly: SINGLE
Write nothing else."""

# verbs that start a separate piece of work; three or more distinct ones suggest a multi-step task
_ACTIONS = (r"clean|summari[sz]e|total|sum up|create|make|build|draft|write|email|e-mail|send|reply|compare|"
            r"extract|convert|merge|combine|split|rename|move|sort|organi[sz]e|archive|zip|translate|chart|"
            r"pivot|update|fill|generate|prepare|transcribe|save|export|import|check|calculate|format|highlight")
_CONNECTORS = r"\b(and then|then|after that|afterwards|next|finally|once (that's|that is|it's) done)\b"


def is_multi_step(text: str) -> bool:
    """Heuristic for chat messages: an explicit list of steps, two or more 'then'-style connectors, or three
    different actions. Skill runs pass their own steps and are not guessed from the text."""
    t = (text or "").strip()
    if not t or t.startswith("Run the playbook"):
        return False
    low = t.lower()
    listed = len(re.findall(r"(?m)^\s*(?:\d+[.)]|[-*•])\s+\S", t))
    if listed >= 2:
        return True
    if len(re.findall(_CONNECTORS, low)) >= 2:
        return True
    verbs = {m.group(0) for m in re.finditer(rf"\b({_ACTIONS})\b", low)}
    return len(verbs) >= 3 and len(low) >= 60


def infer_effect(title: str) -> str:
    t = title.lower()
    if re.search(r"\b(send|e-?mail|reply|draft|forward|invite)\b", t):
        return "email"
    if re.search(r"\b(delete|remove|recycle)\b", t):
        return "delete"
    if re.search(r"\b(move|rename|archive into|file into|sort into)\b", t):
        return "move"
    if re.search(r"\b(open (workbook|deck|document)|live|in the open)\b", t):
        return "office"
    if re.search(r"\b(overwrite|replace|update (the )?(original|existing)|in place|edit the)\b", t):
        return "overwrite"
    if re.search(r"\b(create|save|write|export|build|make|generate|produce|draft|new file|copy)\b", t):
        return "create"
    return "read"


def _clean_title(s: str) -> str:
    s = re.sub(r"^\s*(?:step\s*)?\d+\s*[.):-]\s*", "", s.strip(), flags=re.I)
    s = re.sub(r"^\s*[-*•]\s*", "", s)
    return s.strip().strip("*").strip()[:240]


def parse_plan(text: str) -> list[dict]:
    """Parse the planner's reply into ``[{title, effect, target}]``. ``SINGLE`` or fewer than 2 steps → ``[]``."""
    if not text or re.fullmatch(r"\s*SINGLE\.?\s*", text.strip(), re.I):
        return []
    steps: list[dict] = []
    for line in text.splitlines():
        if not re.match(r"^\s*(?:step\s*)?\d+\s*[.):-]|^\s*[-*•]\s+", line, re.I):
            continue
        parts = [p.strip() for p in line.split("|")]
        title = _clean_title(parts[0])
        if not title:
            continue
        effect = parts[1].lower().strip(" .") if len(parts) > 1 else ""
        if effect not in EFFECTS:
            effect = infer_effect(title)
        target = parts[2].strip(" `'\"") if len(parts) > 2 else ""
        steps.append({"title": title, "effect": effect, "target": target[:300]})
        if len(steps) >= MAX_STEPS:
            break
    return steps if len(steps) >= 2 else []


def make_checklist(steps: Iterable[dict | str]) -> list[dict]:
    out = []
    for i, s in enumerate(steps, 1):
        if isinstance(s, str):
            s = {"title": s, "effect": infer_effect(s), "target": ""}
        title = _clean_title(str(s.get("title") or ""))
        if not title:
            continue
        effect = s.get("effect") if s.get("effect") in EFFECTS else infer_effect(title)
        out.append({"id": f"s{i}", "title": title, "effect": effect, "target": str(s.get("target") or "")[:300],
                    "status": "pending", "attempts": 0, "note": ""})
    for i, s in enumerate(out, 1):  # ids follow the final order
        s["id"] = f"s{i}"
    return out[:MAX_STEPS]


def needs_review(checklist: list[dict], mode: str) -> bool:
    """Whole-task preview: 'always', 'off', or 'risky' (default) = any step that overwrites, moves, deletes,
    emails or edits an open Office file."""
    if mode == "off" or not checklist:
        return False
    return mode == "always" or any(s.get("effect") in RISKY for s in checklist)


# ---------------------------------------------------------------------------
# step instructions (internal messages; the chat does not show them)
# ---------------------------------------------------------------------------
def step_message(checklist: list[dict], i: int, request: str = "") -> str:
    s = checklist[i]
    done = [f"{n}. {x['title']} — done" for n, x in enumerate(checklist[:i], 1)]
    lines = [f"(Plan step {i + 1} of {len(checklist)}: {s['title']}"]
    if s.get("target"):
        lines[0] += f" — {s['target']}"
    lines[0] += ")"
    if done:
        lines.append("Already done:\n" + "\n".join(done))
    lines.append("Do only this step now with your tools, then reply with one short line saying what you did "
                 "(file names and key numbers). Do not start the next step.")
    if request and i == 0:
        lines.append(f"The user's request was: {request[:1500]}")
    return "\n".join(lines)


def retry_message(checklist: list[dict], i: int, problems: list[str]) -> str:
    return (f"(Check failed for step {i + 1}: {checklist[i]['title']}.\nProblems: " + "; ".join(problems[:5]) +
            "\nFix this step now — correct the arguments or try another way — then reply with one short line.)")


def summary_message(checklist: list[dict]) -> str:
    return (f"(All {len(checklist)} plan steps are done and checked. Reply to the user with a short, friendly summary "
            "of what you did, key numbers and the output files. Do not call tools.)")


def stop_message(checklist: list[dict], i: int, problems: list[str]) -> str:
    return (f"(Step {i + 1} — {checklist[i]['title']} — could not be completed: " + "; ".join(problems[:5]) +
            ".\nStop here. Do not call tools. Tell the user briefly what was done, what failed and why, and ask how "
            "they want to continue.)")


# ---------------------------------------------------------------------------
# deterministic checks
# ---------------------------------------------------------------------------
def _result(content: Any) -> dict:
    if isinstance(content, dict):
        return content
    if isinstance(content, str):
        s = content.strip()
        try:
            v = json.loads(s)
            return v if isinstance(v, dict) else {"ok": True, "summary": s}
        except ValueError:
            m = re.match(r'^\{"ok":\s*(true|false)', s)
            if m:  # truncated result
                return {"ok": m.group(1) == "true", "summary": s[:300]}
            return {"ok": True, "summary": s[:300]}
    return {"ok": True, "summary": str(content)[:300]}


def check_file(path: str) -> str | None:
    """None if the file exists and opens; otherwise a short reason."""
    p = Path(path)
    if not p.exists():
        return f"{p.name} was not created"
    if p.is_dir():
        return None
    ext = p.suffix.lower()
    try:
        if p.stat().st_size == 0:
            return f"{p.name} is empty"
        if ext in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook

            wb = load_workbook(p, read_only=True)
            try:
                if not any((ws.max_row or 0) >= 1 and (ws.max_column or 0) >= 1 for ws in wb.worksheets):
                    return f"{p.name} has no data"
            finally:
                wb.close()
        elif ext in (".docx", ".pptx", ".zip"):
            with zipfile.ZipFile(p) as z:
                bad = z.testzip()
                if bad:
                    return f"{p.name} is damaged ({bad})"
        elif ext == ".pdf":
            with open(p, "rb") as f:
                head = f.read(5)
            if head != b"%PDF-":
                return f"{p.name} is not a valid PDF"
        elif ext in (".csv", ".txt", ".md", ".json"):
            p.read_text(encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return None  # a legacy-encoded text file still opens in Excel / Notepad
    except Exception as e:
        return f"{p.name} does not open ({type(e).__name__})"
    return None


def check_step(results: list[Any]) -> tuple[list[str], str]:
    """Check one step from its tool results (ToolMessage contents, in order). Returns (problems, note).

    * the step's last action must have succeeded (an earlier failure the model then fixed is fine);
    * every output file must exist and open;
    * a step that called no tools passes (it may only have needed to answer)."""
    parsed = [_result(r) for r in results]
    problems: list[str] = []
    if parsed and not parsed[-1].get("ok"):
        last = str(parsed[-1].get("summary") or "error")
        if "rejected" not in last.lower():
            problems.append(f"the last action failed: {last[:200]}")
    outputs: list[str] = []
    for r in parsed:
        for o in r.get("outputs") or []:
            if isinstance(o, str) and o not in outputs:
                outputs.append(o)
    for o in outputs:
        why = check_file(o)
        if why:
            problems.append(why)
    rejected = any("rejected" in str(r.get("summary", "")).lower() for r in parsed)
    if rejected and not problems:
        return [], "you rejected an action"
    if problems:
        return problems, ""
    if outputs:
        names = ", ".join(Path(o).name for o in outputs[:3]) + ("…" if len(outputs) > 3 else "")
        return [], f"checked: {names} open{'s' if len(outputs) == 1 else ''} fine"
    return [], "checked" if parsed else "no files needed"


def public_steps(checklist: list[dict]) -> list[dict]:
    return [{k: s.get(k) for k in ("id", "title", "effect", "target", "status", "note")} for s in checklist]
