"""Skills / playbooks (SPEC §15.7): Markdown files with YAML front matter in <data>/skills/."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from core.errors import Conflict, NotFound, ValidationFailed
from core.paths import BACKEND_DIR

BUILTIN_DIR = BACKEND_DIR / "skills_builtin"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
MAX_BYTES = 32 * 1024
MAX_INPUTS = 10
MAX_STEPS = 30
_FRONT = re.compile(r"^﻿?---\s*\n(.*?)\n---\s*(?:\n|$)(.*)\Z", re.S)
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


@dataclass
class Skill:
    id: str
    name: str
    description: str = ""
    triggers: list[str] = field(default_factory=list)
    default_workspace: str | None = None
    inputs: list[dict] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    body: str = ""
    builtin: bool = False
    modified: bool = False
    error: str | None = None

    def public(self, text: str | None = None) -> dict:
        d = {"id": self.id, "name": self.name, "description": self.description, "triggers": self.triggers,
             "default_workspace": self.default_workspace, "inputs": self.inputs, "steps": self.steps,
             "builtin": self.builtin, "modified": self.modified}
        if self.error:
            d["error"] = self.error
        if text is not None:
            d["text"] = text
        return d


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:48].strip("-")
    return s or "skill"


def parse_skill(sid: str, text: str) -> Skill:
    """Parse a skill file. Raises ValidationFailed with a readable message."""
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValidationFailed(f"Skill is larger than {MAX_BYTES // 1024} KB")
    m = _FRONT.match(text.replace("\r\n", "\n"))
    if not m:
        raise ValidationFailed("A skill must start with a '---' YAML front matter block (name, description, steps…)")
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise ValidationFailed(f"Front matter is not valid YAML: {str(e).splitlines()[0]}") from None
    if not isinstance(meta, dict):
        raise ValidationFailed("Front matter must be key: value pairs")
    name = str(meta.get("name") or "").strip()
    if not name:
        raise ValidationFailed("'name' is required")

    def str_list(key: str, limit: int) -> list[str]:
        v = meta.get(key) or []
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list) or not all(isinstance(x, (str, int, float)) for x in v):
            raise ValidationFailed(f"'{key}' must be a list of text lines")
        if len(v) > limit:
            raise ValidationFailed(f"'{key}' has more than {limit} entries")
        return [str(x).strip() for x in v if str(x).strip()]

    steps = str_list("steps", MAX_STEPS)
    if not steps:
        raise ValidationFailed("'steps' must list at least one step")
    inputs = []
    raw_inputs = meta.get("inputs") or []
    if not isinstance(raw_inputs, list) or len(raw_inputs) > MAX_INPUTS:
        raise ValidationFailed(f"'inputs' must be a list of at most {MAX_INPUTS} items")
    seen = set()
    for i, inp in enumerate(raw_inputs):
        if not isinstance(inp, dict) or not re.fullmatch(r"[A-Za-z0-9_]{1,32}", str(inp.get("name") or "")):
            raise ValidationFailed(f"input #{i + 1} needs a 'name' (letters, digits, _)")
        if inp["name"] in seen:
            raise ValidationFailed(f"input '{inp['name']}' is listed twice")
        seen.add(inp["name"])
        d = inp.get("default")
        inputs.append({"name": inp["name"], "prompt": str(inp.get("prompt") or inp["name"]).strip(),
                       "default": None if d is None else str(d)})
    dw = meta.get("default_workspace")
    return Skill(id=sid, name=name[:120], description=str(meta.get("description") or "").strip()[:500],
                 triggers=str_list("triggers", 20), default_workspace=str(dw) if dw else None, inputs=inputs,
                 steps=steps, body=m.group(2).strip())


def render_steps(skill: Skill, values: dict[str, Any] | None = None) -> list[str]:
    """The skill's steps with inputs filled in — the plan for plan → do → check (SPEC §31.1)."""
    vals: dict[str, str] = {}
    for inp in skill.inputs:
        v = (values or {}).get(inp["name"])
        v = str(v).strip() if v is not None else ""
        vals[inp["name"]] = v or str(inp.get("default") or "")
    return [_PLACEHOLDER.sub(lambda m: vals.get(m.group(1), m.group(0)), s) for s in skill.steps]


def render(skill: Skill, values: dict[str, Any] | None = None) -> str:
    """The chat message that runs a skill (inputs substituted, steps numbered)."""
    vals: dict[str, str] = {}
    missing = []
    for inp in skill.inputs:
        v = (values or {}).get(inp["name"])
        v = str(v).strip() if v is not None else ""
        if not v and inp.get("default") is not None:
            v = inp["default"]
        if not v:
            missing.append(inp["prompt"])
        vals[inp["name"]] = v
    if missing:
        raise ValidationFailed("Please fill in: " + ", ".join(missing))

    def sub(s: str) -> str:
        return _PLACEHOLDER.sub(lambda m: vals.get(m.group(1), m.group(0)), s)

    out = [f'Run the playbook "{skill.name}".']
    if skill.description:
        out.append(sub(skill.description))
    if skill.inputs:
        out.append("\nInputs:\n" + "\n".join(f"- {i['prompt']}: {vals[i['name']]}" for i in skill.inputs))
    if skill.default_workspace:
        out.append(f"\nWork in: {sub(skill.default_workspace)}")
    out.append("\nSteps:\n" + "\n".join(f"{n}. {sub(s)}" for n, s in enumerate(skill.steps, 1)))
    if skill.body:
        out.append("\nGuidance:\n" + sub(skill.body))
    return "\n".join(out)


def to_text(name: str, description: str, steps: list[str], triggers: list[str] | None = None,
            inputs: list[dict] | None = None, body: str = "") -> str:
    meta: dict[str, Any] = {"name": name, "description": description}
    if triggers:
        meta["triggers"] = triggers
    if inputs:
        meta["inputs"] = inputs
    meta["steps"] = steps
    fm = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, width=1000).strip()
    return f"---\n{fm}\n---\n\n{body.strip()}\n"


class SkillStore:
    def __init__(self, directory: Path, builtin_dir: Path = BUILTIN_DIR):
        self.dir = Path(directory)
        self.builtin_dir = Path(builtin_dir)
        self.dir.mkdir(parents=True, exist_ok=True)

    # ---- built-ins ---------------------------------------------------------
    def _builtin_ids(self) -> list[str]:
        return sorted(p.stem for p in self.builtin_dir.glob("*.md")) if self.builtin_dir.is_dir() else []

    def _manifest(self) -> Path:
        return self.dir / ".installed.json"

    def _superseded(self) -> dict[str, list[str]]:
        try:
            return json.loads((self.builtin_dir / "_superseded.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def install_builtins(self) -> list[str]:
        """Copy built-ins that were never installed. Edited or deleted ones are left alone.

        An installed copy that is byte-for-byte an older release of a built-in (listed by hash in
        ``_superseded.json``) was never edited by the user, so it is replaced by the new release.
        """
        try:
            done = set(json.loads(self._manifest().read_text(encoding="utf-8")))
        except (OSError, ValueError):
            done = set()
        added = []
        for sid, hashes in self._superseded().items():
            target, src = self.dir / f"{sid}.md", self.builtin_dir / f"{sid}.md"
            if target.is_file() and src.is_file():
                try:
                    cur = hashlib.sha256(target.read_text(encoding="utf-8").replace("\r\n", "\n").encode()).hexdigest()
                except OSError:
                    continue
                if cur in hashes:
                    shutil.copyfile(src, target)
                    added.append(sid)
        for sid in self._builtin_ids():
            if sid in done:
                continue
            target = self.dir / f"{sid}.md"
            if not target.exists():
                shutil.copyfile(self.builtin_dir / f"{sid}.md", target)
                added.append(sid)
            done.add(sid)
        self._manifest().write_text(json.dumps(sorted(done)), encoding="utf-8")
        return added

    def reset(self, sid: str) -> dict:
        src = self.builtin_dir / f"{sid}.md"
        if not src.exists():
            raise NotFound(f"'{sid}' is not a built-in skill")
        shutil.copyfile(src, self.dir / f"{sid}.md")
        return self.get(sid)

    # ---- CRUD --------------------------------------------------------------
    def _path(self, sid: str) -> Path:
        if not ID_RE.match(sid or ""):
            raise NotFound(f"Skill '{sid}' not found")
        return self.dir / f"{sid}.md"

    def _load(self, p: Path) -> tuple[Skill, str]:
        text = p.read_text(encoding="utf-8", errors="replace")
        builtin = (self.builtin_dir / p.name).exists()
        try:
            sk = parse_skill(p.stem, text)
        except ValidationFailed as e:
            sk = Skill(id=p.stem, name=p.stem, error=e.message)
        sk.builtin = builtin
        if builtin:
            try:
                sk.modified = (self.builtin_dir / p.name).read_text(encoding="utf-8") != text
            except OSError:
                pass
        return sk, text

    def list(self) -> list[dict]:
        out = []
        for p in sorted(self.dir.glob("*.md")):
            if ID_RE.match(p.stem):
                out.append(self._load(p)[0].public())
        return sorted(out, key=lambda d: (not d["builtin"], d["name"].lower()))

    def get(self, sid: str) -> dict:
        p = self._path(sid)
        if not p.exists():
            raise NotFound(f"Skill '{sid}' not found")
        sk, text = self._load(p)
        return sk.public(text)

    def skill(self, sid: str) -> Skill:
        p = self._path(sid)
        if not p.exists():
            raise NotFound(f"Skill '{sid}' not found")
        sk, _ = self._load(p)
        if sk.error:
            raise ValidationFailed(f"This skill has an error: {sk.error}")
        return sk

    def create(self, text: str, sid: str | None = None) -> dict:
        sk = parse_skill("new", text)
        sid = sid or slugify(sk.name)
        if not ID_RE.match(sid):
            raise ValidationFailed("id must be 1-48 chars of a-z, 0-9 and '-'")
        if self._path(sid).exists():
            raise Conflict(f"A skill with id '{sid}' already exists")
        self._write(sid, text)
        return self.get(sid)

    def update(self, sid: str, text: str) -> dict:
        p = self._path(sid)
        if not p.exists():
            raise NotFound(f"Skill '{sid}' not found")
        parse_skill(sid, text)
        self._write(sid, text)
        return self.get(sid)

    def delete(self, sid: str) -> None:
        p = self._path(sid)
        if not p.exists():
            raise NotFound(f"Skill '{sid}' not found")
        p.unlink()

    def unique_id(self, base: str) -> str:
        sid, n = base[:44], 2
        while self._path(sid).exists():
            sid = f"{base[:44]}-{n}"
            n += 1
        return sid

    def _write(self, sid: str, text: str) -> None:
        p = self._path(sid)
        tmp = p.with_suffix(".md.tmp")
        tmp.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
        tmp.replace(p)


def draft_from_thread(thread: dict, store: SkillStore) -> dict:
    """'Save run as skill': first user prompt + successful tool calls in order → an unsaved skill text."""
    from tools.base import summarize_call

    msgs = thread.get("messages") or []
    first = next((m.get("content") or "" for m in msgs if m.get("role") == "user"), "").strip()
    first = first.removeprefix("▶").strip()  # a skill run shows as "▶ <name>"
    ok_ids: dict[str, bool] = {}
    for m in msgs:
        if m.get("role") == "tool":
            ok = True
            try:
                ok = json.loads(m.get("content") or "{}").get("ok", True) is not False
            except (ValueError, AttributeError):
                ok = "rejected" not in (m.get("content") or "").lower()
            ok_ids[m.get("tool_call_id") or ""] = ok
    steps = []
    for m in msgs:
        if m.get("role") != "assistant":
            continue
        for tc in m.get("tool_calls") or []:
            if ok_ids.get(tc.get("id") or "", False):
                s = summarize_call(tc.get("name") or "", tc.get("args") or {})
                if s and (not steps or steps[-1] != s):
                    steps.append(s)
    if not steps:
        raise ValidationFailed("This chat has no successful steps to save as a skill")
    title = (thread.get("title") or first or "My skill").removeprefix("▶").strip().splitlines()[0][:60]
    if title and title == first:  # re-saving a skill run: keep the new skill's name distinct
        title = f"{title} (from chat)"
    name = title if title != "New chat" else (first[:60] or "My skill")
    text = to_text(name, first[:300], steps[:MAX_STEPS],
                   body="Saved from a chat. Adjust the steps above for new files: the assistant follows them in "
                        "order and uses the tools that fit each step.")
    return {"id": store.unique_id(slugify(name)), "text": text}
