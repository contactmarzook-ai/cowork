"""Projects (SPEC §33.1): per-project instructions, reference files and a larger memory, chosen per chat.

The assistant may *suggest* memory with the ``suggest_memory`` tool; a suggestion is only saved into the
project's memory when the user accepts it.
"""
from __future__ import annotations

import uuid
from pathlib import Path

from core.db import Database
from security.backup import now_iso
from core.errors import NotFound, ValidationFailed

MAX_NAME = 80
MAX_INSTRUCTIONS = 4000      # characters, all injected
MAX_MEMORY = 16000           # characters stored (the workspace note is 1 KB)
INJECT_MEMORY = 4000         # characters of memory given to the assistant per turn (newest lines first)
MAX_REFERENCE_FILES = 20
MAX_SUGGESTION = 300

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, instructions TEXT NOT NULL DEFAULT '', memory TEXT NOT NULL DEFAULT '',
  files_json TEXT NOT NULL DEFAULT '[]', created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS project_suggestions (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, thread_id TEXT, text TEXT NOT NULL, status TEXT NOT NULL,
  created_at TEXT, decided_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_project_suggestions ON project_suggestions(project_id, status);
"""


class ProjectStore:
    def __init__(self, db: Database, sandbox=None):
        self.db = db
        self.sandbox = sandbox  # reference files must be inside an approved workspace
        with db._lock:
            db.conn.executescript(SCHEMA)

    # ---- projects ------------------------------------------------------
    def _row(self, r: dict) -> dict:
        import json

        files = json.loads(r.get("files_json") or "[]")
        chats = self.db.one("SELECT count(*) AS n FROM threads WHERE project_id=?", (r["id"],))["n"]
        pending = self.db.one("SELECT count(*) AS n FROM project_suggestions WHERE project_id=? AND status='pending'",
                              (r["id"],))["n"]
        return {"id": r["id"], "name": r["name"], "instructions": r["instructions"], "memory": r["memory"],
                "files": [{"path": f, "name": Path(f).name, "exists": Path(f).exists()} for f in files],
                "chats": chats, "pending_suggestions": pending, "created_at": r["created_at"],
                "updated_at": r["updated_at"], "limits": {"instructions": MAX_INSTRUCTIONS, "memory": MAX_MEMORY,
                                                          "files": MAX_REFERENCE_FILES}}

    def list(self) -> list[dict]:
        return [self._row(r) for r in self.db.query("SELECT * FROM projects ORDER BY lower(name)")]

    def get(self, pid: str) -> dict:
        r = self.db.one("SELECT * FROM projects WHERE id=?", (pid,))
        if not r:
            raise NotFound("Project not found")
        return self._row(r)

    def _validate(self, name=None, instructions=None, memory=None, files=None) -> dict:
        import json

        out: dict = {}
        if name is not None:
            name = name.strip()
            if not name or len(name) > MAX_NAME:
                raise ValidationFailed(f"A project needs a name (up to {MAX_NAME} characters)")
            out["name"] = name
        if instructions is not None:
            if len(instructions) > MAX_INSTRUCTIONS:
                raise ValidationFailed(f"Project instructions are limited to {MAX_INSTRUCTIONS:,} characters")
            out["instructions"] = instructions.replace("\r\n", "\n").strip()
        if memory is not None:
            if len(memory) > MAX_MEMORY:
                raise ValidationFailed(f"Project memory is limited to {MAX_MEMORY:,} characters")
            out["memory"] = memory.replace("\r\n", "\n").strip()
        if files is not None:
            if len(files) > MAX_REFERENCE_FILES:
                raise ValidationFailed(f"A project can have up to {MAX_REFERENCE_FILES} reference files")
            resolved = []
            for f in files:
                p = self.sandbox.resolve(f, must_exist=True) if self.sandbox is not None else Path(f)
                if str(p) not in resolved:
                    resolved.append(str(p))
            out["files_json"] = json.dumps(resolved)
        return out

    def create(self, name: str, instructions: str = "", memory: str = "", files: list[str] | None = None) -> dict:
        v = self._validate(name, instructions, memory, files or [])
        pid = "prj_" + uuid.uuid4().hex[:10]
        now = now_iso()
        self.db.execute("INSERT INTO projects(id,name,instructions,memory,files_json,created_at,updated_at) "
                        "VALUES (?,?,?,?,?,?,?)", (pid, v["name"], v.get("instructions", ""), v.get("memory", ""),
                                                   v["files_json"], now, now))
        return self.get(pid)

    def update(self, pid: str, **fields) -> dict:
        self.get(pid)
        v = self._validate(**{k: fields.get(k) for k in ("name", "instructions", "memory", "files")})
        if v:
            sets = ", ".join(f"{k}=?" for k in v)
            self.db.execute(f"UPDATE projects SET {sets}, updated_at=? WHERE id=?", (*v.values(), now_iso(), pid))
        return self.get(pid)

    def delete(self, pid: str) -> None:
        self.get(pid)
        self.db.execute("UPDATE threads SET project_id=NULL WHERE project_id=?", (pid,))
        self.db.execute("DELETE FROM project_suggestions WHERE project_id=?", (pid,))
        self.db.execute("DELETE FROM projects WHERE id=?", (pid,))

    # ---- chats -----------------------------------------------------------
    def set_thread(self, tid: str, pid: str | None) -> None:
        if pid:
            self.get(pid)
        self.db.execute("UPDATE threads SET project_id=? WHERE thread_id=?", (pid or None, tid))

    def for_thread(self, tid: str | None) -> dict | None:
        if not tid:
            return None
        r = self.db.one("SELECT p.* FROM threads t JOIN projects p ON p.id=t.project_id WHERE t.thread_id=?", (tid,))
        return self._row(r) if r else None

    # ---- the assistant's view ------------------------------------------------
    @staticmethod
    def prompt_block(project: dict) -> str:
        parts = [f"\nProject: {project['name']} (this chat belongs to it)."]
        if project["instructions"]:
            parts.append("Project instructions (from the user — follow them unless they conflict with the rules "
                         "above):\n" + project["instructions"])
        mem = project["memory"]
        if mem:
            if len(mem) > INJECT_MEMORY:  # keep the newest lines (appended last)
                mem = "…\n" + mem[-INJECT_MEMORY:].split("\n", 1)[-1]
            parts.append("Project memory (facts and preferences the user approved):\n" + mem)
        files = [f for f in project["files"] if f["exists"]]
        if files:
            parts.append("Project reference files (read them when relevant):\n"
                         + "\n".join(f"- {f['path']}" for f in files))
        parts.append("If you learn a lasting fact or preference worth keeping for this project, call suggest_memory "
                     "once with one short sentence; the user decides whether to save it.")
        return "\n".join(parts) + "\n"

    # ---- memory suggestions --------------------------------------------------
    def suggest(self, tid: str | None, text: str) -> dict:
        project = self.for_thread(tid)
        if project is None:
            raise ValidationFailed("This chat is not in a project, so there is no project memory to suggest for")
        text = " ".join((text or "").split())[:MAX_SUGGESTION]
        if not text:
            raise ValidationFailed("The suggestion is empty")
        if text.lower() in project["memory"].lower():
            return {"id": None, "status": "duplicate", "text": text, "project": project["name"]}
        dup = self.db.one("SELECT * FROM project_suggestions WHERE project_id=? AND lower(text)=lower(?) "
                          "AND status IN ('pending','dismissed')", (project["id"], text))
        if dup:
            return {**dup, "project": project["name"]}
        sid = "sug_" + uuid.uuid4().hex[:10]
        self.db.execute("INSERT INTO project_suggestions(id,project_id,thread_id,text,status,created_at) "
                        "VALUES (?,?,?,?,?,?)", (sid, project["id"], tid, text, "pending", now_iso()))
        return {**self.db.one("SELECT * FROM project_suggestions WHERE id=?", (sid,)), "project": project["name"]}

    def suggestions(self, *, project_id: str | None = None, thread_id: str | None = None,
                    status: str | None = "pending") -> list[dict]:
        sql, args = "SELECT * FROM project_suggestions WHERE 1=1", []
        if project_id:
            sql += " AND project_id=?"
            args.append(project_id)
        if thread_id:
            sql += " AND thread_id=?"
            args.append(thread_id)
        if status:
            sql += " AND status=?"
            args.append(status)
        return self.db.query(sql + " ORDER BY created_at", tuple(args))

    def decide(self, sid: str, decision: str, text: str | None = None) -> dict:
        s = self.db.one("SELECT * FROM project_suggestions WHERE id=?", (sid,))
        if not s:
            raise NotFound("Suggestion not found")
        if decision not in ("accept", "dismiss"):
            raise ValidationFailed("decision must be 'accept' or 'dismiss'")
        if s["status"] != "pending":
            raise ValidationFailed("This suggestion was already decided")
        if decision == "accept":
            line = " ".join((text if text is not None else s["text"]).split())[:MAX_SUGGESTION]
            if not line:
                raise ValidationFailed("The memory line is empty")
            project = self.get(s["project_id"])
            memory = (project["memory"] + "\n" if project["memory"] else "") + f"- {line}"
            if len(memory) > MAX_MEMORY:
                raise ValidationFailed("Project memory is full — remove older lines in the project first")
            self.update(s["project_id"], memory=memory)
            self.db.execute("UPDATE project_suggestions SET status='accepted', text=?, decided_at=? WHERE id=?",
                            (line, now_iso(), sid))
        else:
            self.db.execute("UPDATE project_suggestions SET status='dismissed', decided_at=? WHERE id=?",
                            (now_iso(), sid))
        return self.db.one("SELECT * FROM project_suggestions WHERE id=?", (sid,))


STORE: ProjectStore | None = None  # set by the app container; read by the suggest_memory tool
