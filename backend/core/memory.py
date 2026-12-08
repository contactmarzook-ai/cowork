"""Workspace memory (SPEC §15.8): one short user-written note per workspace, injected into the prompt."""
from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from core.errors import ValidationFailed

MAX_SAVE_BYTES = 4096
INJECT_LIMIT = 1024
_HEADER = re.compile(r"^<!-- workspace: .* -->\n?")


def _key(workspace_path: str) -> str:
    norm = os.path.normcase(os.path.normpath(workspace_path))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


class MemoryStore:
    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, workspace_path: str) -> Path:
        return self.dir / f"{_key(workspace_path)}.md"

    def get(self, workspace_path: str) -> dict:
        p = self.path_for(workspace_path)
        text, updated = "", None
        if p.exists():
            text = _HEADER.sub("", p.read_text(encoding="utf-8", errors="replace"), count=1)
            updated = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()
        return {"path": str(p), "text": text, "bytes": len(text.encode("utf-8")),
                "injected_bytes_limit": INJECT_LIMIT, "updated_at": updated}

    def put(self, workspace_path: str, text: str) -> dict:
        text = (text or "").replace("\r\n", "\n").strip() + "\n"
        if not text.strip():
            self.delete(workspace_path)
            return self.get(workspace_path)
        if len(text.encode("utf-8")) > MAX_SAVE_BYTES:
            raise ValidationFailed(f"Workspace notes are limited to {MAX_SAVE_BYTES // 1024} KB "
                                   f"(only the first {INJECT_LIMIT} bytes are given to the assistant)")
        p = self.path_for(workspace_path)
        tmp = p.with_suffix(".md.tmp")
        tmp.write_text(f"<!-- workspace: {workspace_path} -->\n{text}", encoding="utf-8")
        tmp.replace(p)
        return self.get(workspace_path)

    def delete(self, workspace_path: str) -> None:
        self.path_for(workspace_path).unlink(missing_ok=True)

    def prompt_notes(self, workspaces: list[dict], limit: int = INJECT_LIMIT) -> str:
        """All workspace notes, capped at ``limit`` UTF-8 bytes, cut at a line boundary."""
        parts = []
        for w in workspaces:
            t = self.get(w["path"])["text"].strip()
            if t:
                parts.append(f"[{w.get('label') or Path(w['path']).name}]\n{t}")
        full = "\n".join(parts)
        if len(full.encode("utf-8")) <= limit:
            return full
        marker = "\n… (notes truncated)"
        budget = limit - len(marker.encode("utf-8"))
        out, used = [], 0
        for line in full.split("\n"):
            n = len(line.encode("utf-8")) + 1
            if used + n > budget:
                break
            out.append(line)
            used += n
        return "\n".join(out).rstrip() + marker
