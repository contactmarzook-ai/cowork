"""Deterministic Flows (SPEC §27.1): saved, replayable step lists that run through the tool registry with no LLM.

A flow is one JSON file in ``<data>/flows/<id>.json``::

    {"id", "name", "description", "mode": "background" | "visual", "visual": {"slow_mo"},
     "inputs": [{"name", "type", "default"}],
     "steps": [{"id", "tool", "args", "require_approval", "continue_on_error", "enabled", "title"}]}

``mode``: Background flows (the default) work through Python, COM and the Office tools; Visual flows (SPEC §42)
click and type on screen in a visible browser or desktop app, by the exact selectors locked in when the flow was
saved from a successful chat run.

Step arguments may reference ``{{input.<name>}}`` and ``{{steps.<id>.<field>}}`` (``ok``, ``summary``, ``output``
(the first file written), ``outputs``, ``text`` (an ``llm_prompt`` answer) or ``data.<key>…``). Two step kinds are
not registry tools: ``human_review`` (pause and show a message) and ``llm_prompt`` (the only step that uses the
model)."""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.errors import NotFound, ValidationFailed

HUMAN_REVIEW = "human_review"
LLM_PROMPT = "llm_prompt"
SPECIAL = (HUMAN_REVIEW, LLM_PROMPT)
INPUT_TYPES = ("text", "path", "number")
MODES = ("background", "visual")
VISUAL_GROUPS = ("visual_web", "visual_desktop")  # = core.visual.GROUPS (no import: flows stay dependency-free)
MAX_STEPS = 100
REF = re.compile(r"\{\{\s*(input|steps)\.([A-Za-z0-9_\-]+)((?:\.[A-Za-z0-9_\-]+)*)\s*\}\}")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_\-]{0,39}$")
_ID = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
# tools that only exist for the chat (planning, memory) never become flow steps
SKIP_FROM_THREAD = {"remember", "forget", "app_list_windows"}


class FlowError(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# substitution
# ---------------------------------------------------------------------------
def step_value(results: dict[str, dict], sid: str, path: str) -> Any:
    if sid not in results:
        raise FlowError(f"{{{{steps.{sid}…}}}} refers to a step that has not run (yet)")
    cur: Any = results[sid]
    for part in [p for p in path.split(".") if p] or ["output"]:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise FlowError(f"Step '{sid}' has no field '{path.lstrip('.')}'")
    return cur


def render(value: Any, inputs: dict[str, Any], results: dict[str, dict], *, dry: bool = False) -> Any:
    """Fill ``{{input.x}}`` / ``{{steps.id.field}}`` in strings, lists and dicts. A string that is exactly one
    reference keeps the referenced value's type. ``dry``: unresolvable step references become a readable label."""
    if isinstance(value, dict):
        return {k: render(v, inputs, results, dry=dry) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, inputs, results, dry=dry) for v in value]
    if not isinstance(value, str) or "{{" not in value:
        return value

    def one(m: re.Match) -> Any:
        kind, name, path = m.group(1), m.group(2), m.group(3)
        if kind == "input":
            if name not in inputs:
                raise FlowError(f"Missing input '{name}'")
            return inputs[name]
        if dry and name not in results:
            return f"‹{(path.lstrip('.') or 'output')} of step {name}›"
        return step_value(results, name, path)

    whole = REF.fullmatch(value.strip())
    if whole:
        return one(whole)
    return REF.sub(lambda m: _text(one(m)), value)


def _text(v: Any) -> str:
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return "" if v is None else str(v)


def references(value: Any) -> list[tuple[str, str]]:
    """All ``(kind, name)`` references in a value."""
    s = json.dumps(value, ensure_ascii=False, default=str)
    return [(m.group(1), m.group(2)) for m in REF.finditer(s)]


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------
def normalize(raw: dict, known_tools: set[str] | None = None) -> dict:
    if not isinstance(raw, dict):
        raise ValidationFailed("A flow must be an object")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValidationFailed("Give the flow a name")
    inputs = []
    seen: set[str] = set()
    for i in raw.get("inputs") or []:
        if not isinstance(i, dict):
            raise ValidationFailed("Each input needs a name")
        n = str(i.get("name") or "").strip()
        if not _NAME.match(n):
            raise ValidationFailed(f"Input name '{n}' must be letters, digits, _ or - (start with a letter)")
        if n in seen:
            raise ValidationFailed(f"Input '{n}' is listed twice")
        seen.add(n)
        typ = i.get("type") or "text"
        if typ not in INPUT_TYPES:
            raise ValidationFailed(f"Input '{n}' type must be one of {', '.join(INPUT_TYPES)}")
        default = i.get("default")
        inputs.append({"name": n, "type": typ, "default": None if default in (None, "") else default,
                       "label": str(i.get("label") or "")[:80]})
    steps = []
    ids: set[str] = set()
    raw_steps = raw.get("steps") or []
    if not isinstance(raw_steps, list):
        raise ValidationFailed("steps must be a list")
    if len(raw_steps) > MAX_STEPS:
        raise ValidationFailed(f"A flow can have at most {MAX_STEPS} steps")
    for n, s in enumerate(raw_steps, 1):
        if not isinstance(s, dict):
            raise ValidationFailed(f"Step {n} is not valid")
        sid = str(s.get("id") or f"s{n}")
        if not _ID.match(sid) or sid in ids:
            sid = f"s{n}"
            while sid in ids:
                sid += "x"
        tool = str(s.get("tool") or "")
        if tool not in SPECIAL and known_tools is not None and tool not in known_tools:
            raise ValidationFailed(f"Step {n}: unknown tool '{tool}'")
        args = s.get("args") or {}
        if not isinstance(args, dict):
            raise ValidationFailed(f"Step {n}: args must be an object")
        if tool == LLM_PROMPT and not str(args.get("prompt") or "").strip():
            raise ValidationFailed(f"Step {n}: an AI step needs a prompt")
        for kind, ref in references(args):
            if kind == "input" and ref not in seen:
                raise ValidationFailed(f"Step {n} uses {{{{input.{ref}}}}} but the flow has no input '{ref}'")
            if kind == "steps" and ref not in ids:
                raise ValidationFailed(f"Step {n} uses {{{{steps.{ref}…}}}} — it can only use earlier steps")
        ids.add(sid)
        steps.append({"id": sid, "tool": tool, "args": args, "title": str(s.get("title") or "")[:120],
                      "require_approval": bool(s.get("require_approval", tool == HUMAN_REVIEW)),
                      "continue_on_error": bool(s.get("continue_on_error", False)),
                      "enabled": bool(s.get("enabled", True))})
    mode = raw.get("mode") or "background"
    if mode not in MODES:
        raise ValidationFailed("mode must be 'background' or 'visual'")
    vis = raw.get("visual") if isinstance(raw.get("visual"), dict) else {}
    try:
        slow_mo = max(0, min(2000, int(vis.get("slow_mo", 250))))
    except (TypeError, ValueError):
        raise ValidationFailed("visual.slow_mo must be a number of milliseconds (0–2000)") from None
    out = {"id": raw.get("id"), "name": name[:80], "description": str(raw.get("description") or "")[:500],
           "mode": mode, "inputs": inputs, "steps": steps, "created_at": raw.get("created_at"),
           "updated_at": raw.get("updated_at"), "source_thread": raw.get("source_thread")}
    if mode == "visual":
        out["visual"] = {"slow_mo": slow_mo}
    return out


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------
class FlowStore:
    def __init__(self, root: Path, known_tools: callable | None = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._known = known_tools
        self._lock = threading.Lock()

    def _tools(self) -> set[str] | None:
        return set(self._known()) if self._known else None

    def _path(self, fid: str) -> Path:
        if not _ID.match(fid or ""):
            raise NotFound(f"Flow {fid} not found")
        return self.root / f"{fid}.json"

    def list(self) -> list[dict]:
        out = []
        for p in sorted(self.root.glob("*.json")):
            try:
                f = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append({"id": f.get("id") or p.stem, "name": f.get("name") or p.stem,
                        "description": f.get("description") or "", "steps": len(f.get("steps") or []),
                        "mode": f.get("mode") or "background",
                        "inputs": f.get("inputs") or [], "updated_at": f.get("updated_at")})
        out.sort(key=lambda f: (f["name"].lower(), f["id"]))
        return out

    def get(self, fid: str) -> dict:
        p = self._path(fid)
        if not p.is_file():
            raise NotFound(f"Flow {fid} not found")
        f = json.loads(p.read_text(encoding="utf-8"))
        f["id"] = fid
        return f

    def save(self, raw: dict, fid: str | None = None) -> dict:
        flow = normalize(raw, self._tools())
        with self._lock:
            fid = fid or flow.get("id") or ("fl_" + uuid.uuid4().hex[:10])
            path = self._path(fid)
            old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            flow["id"] = fid
            flow["created_at"] = old.get("created_at") or flow.get("created_at") or now_iso()
            flow["updated_at"] = now_iso()
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(flow, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        return flow

    def delete(self, fid: str) -> None:
        p = self._path(fid)
        if not p.is_file():
            raise NotFound(f"Flow {fid} not found")
        p.unlink()


PATH_KEYS = {"path", "folder", "src", "dest", "root", "output", "directory", "paths", "files"}


def _is_path_key(k: str) -> bool:
    return k in PATH_KEYS or k.endswith("_path") or k.endswith("_folder") or k.endswith("_dir")


def _split(value: str) -> tuple[str, str, str] | None:
    """``(folder, separator, name)`` for an absolute path, else None."""
    if not (len(value) > 2 and (value[1] == ":" or value.startswith(("/", "\\")))):
        return None
    i = max(value.rfind("/"), value.rfind("\\"))
    if i <= 0:
        return None
    return value[:i], value[i], value[i + 1:]


def parameterize(steps: list[dict]) -> tuple[list[dict], list[dict]]:
    """Turn the folders of absolute file/folder arguments into flow inputs (``{{input.folder}}``), so a saved flow can
    be pointed at another folder. A value whose last part has no extension is taken as a folder itself.
    Returns ``(inputs, steps)``."""
    folders: dict[str, tuple[str, str]] = {}  # lower-case folder -> (input name, original folder)

    def norm(v: str) -> str:
        return v.rstrip("/\\").lower()

    def values(v: Any):
        if isinstance(v, list):
            for x in v:
                yield from values(x)
        elif isinstance(v, str):
            yield v

    for st in steps:  # pass 1: which folders are used
        for k, v in st["args"].items():
            if not _is_path_key(k):
                continue
            for val in values(v):
                parts = _split(val)
                if not parts:
                    continue
                folder = parts[0] if "." in parts[2] else val.rstrip("/\\")
                if norm(folder) not in folders:
                    folders[norm(folder)] = ("folder" if not folders else f"folder{len(folders) + 1}", folder)

    def sub(v: Any) -> Any:
        if isinstance(v, list):
            return [sub(x) for x in v]
        if not isinstance(v, str):
            return v
        if norm(v) in folders:
            return f"{{{{input.{folders[norm(v)][0]}}}}}"
        parts = _split(v)
        if parts and norm(parts[0]) in folders:
            return f"{{{{input.{folders[norm(parts[0])][0]}}}}}{parts[1]}{parts[2]}"
        return v

    out = [{**st, "args": {k: sub(v) if _is_path_key(k) else v for k, v in st["args"].items()}} for st in steps]
    inputs = [{"name": n, "type": "path", "default": orig, "label": "Folder" if n == "folder" else f"Folder {n[6:]}"}
              for n, orig in folders.values()]
    return inputs, out


TYPED_TEXT_TOOLS = ("browser_type", "app_type")  # visual steps whose typed text becomes a flow input (SPEC §42.7)


def _input_name(label: str, taken: set[str]) -> str:
    words = re.findall(r"[a-z0-9]+", (label or "").lower())[:4]
    base = "_".join(words) or "text"
    if not base[0].isalpha():
        base = "f_" + base
    base = base[:32]
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name


def parameterize_text(steps: list[dict], inputs: list[dict]) -> tuple[list[dict], list[dict]]:
    """Visual flows: the text typed into each field becomes a flow input named after the field (``Vendor name`` →
    ``{{input.vendor_name}}``), with what was typed as its default, so the next run can type something else.
    Passwords never get here (the visual tools refuse password fields). Returns ``(inputs, steps)``."""
    taken = {i["name"] for i in inputs}
    out_inputs, out_steps = list(inputs), []
    for st in steps:
        args = dict(st.get("args") or {})
        text = args.get("text")
        if st.get("tool") in TYPED_TEXT_TOOLS and isinstance(text, str) and text and "{{" not in text:
            label = str(args.get("label") or args.get("name") or args.get("automation_id") or "")
            name = _input_name(label, taken)
            taken.add(name)
            out_inputs.append({"name": name, "type": "text", "default": text, "label": (label or name)[:80]})
            args["text"] = f"{{{{input.{name}}}}}"
        out_steps.append({**st, "args": args})
    return out_inputs, out_steps


def steps_from_messages(messages: list) -> list[dict]:
    """Tool calls that succeeded in a chat, in order, as flow steps (``messages`` = LangChain messages).

    A visual step is saved with the arguments it really used (``data.locked_args``: the DOM selector or the
    accessibility-tree id it clicked, not the element number the model gave), so the flow replays without a model.
    A dry-run (highlight-only) step is not a success to lock in."""
    from langchain_core.messages import AIMessage, ToolMessage

    ok_ids: set[str] = set()
    locked: dict[str, dict] = {}
    for m in messages:
        if isinstance(m, ToolMessage):
            body: dict = {}
            try:
                body = json.loads(m.content) if isinstance(m.content, str) else {}
                ok = bool(body.get("ok"))
            except ValueError:
                ok = getattr(m, "status", "success") != "error"
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            if ok and data.get("highlight_only"):
                continue
            if ok:
                ok_ids.add(m.tool_call_id)
                if isinstance(data.get("locked_args"), dict):
                    locked[m.tool_call_id] = data["locked_args"]
    steps = []
    for m in messages:
        if isinstance(m, AIMessage):
            for c in m.tool_calls:
                if c["id"] in ok_ids and c["name"] not in SKIP_FROM_THREAD:
                    args = dict(locked.get(c["id"]) or c["args"] or {})
                    steps.append({"id": f"s{len(steps) + 1}", "tool": c["name"], "args": args})
    return steps


def is_visual_tool(name: str, group_of: Any = None) -> bool:
    """``group_of(name)`` -> the tool's group (the registry); without it, by the visual tools' name prefixes."""
    if group_of is not None:
        try:
            return group_of(name) in VISUAL_GROUPS
        except Exception:
            return False
    return name.startswith(("browser_", "app_"))


# ---------------------------------------------------------------------------
# replay by text or voice (SPEC §42.5): "run the Vendor upload flow" starts that saved flow with no model
# ---------------------------------------------------------------------------
_RUN_CMD = re.compile(
    r"^\s*(?:please\s+)?(?:run|replay|start|play|execute|launch)\s+(?:the\s+|my\s+)?(?:(?:saved\s+)?flow\s+)?"
    r"(?P<name>.+?)(?:\s+(?:flow|workflow))?\s*[.!]?\s*$", re.IGNORECASE)


def _words(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", s.lower()))


def match_flow(text: str, flows: list[dict]) -> dict | None:
    """The saved flow a "run/replay/start <name> [flow]" command names, or None. Exact name first (ignoring case
    and punctuation), then a unique flow whose name contains the spoken words. Never guesses between several."""
    m = _RUN_CMD.match(text or "")
    if not m:
        return None
    want = _words(m.group("name"))
    if not want:
        return None
    for f in flows:
        if _words(f.get("name") or "") == want:
            return f
    hits = [f for f in flows if want in _words(f.get("name") or "") or _words(f.get("name") or "") in want]
    hits = [f for f in hits if len(_words(f.get("name") or "")) >= 3]
    return hits[0] if len(hits) == 1 else None
