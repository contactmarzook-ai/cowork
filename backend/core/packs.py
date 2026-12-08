"""Shareable role packs (``.stardesk-pack``): skills + templates + a starter workspace memory (SPEC §23.3).

A pack is a plain zip. Importing is two-step (preview, then confirm) and refuses anything that could run code
or escape the target folder: absolute paths, ``..``, drive letters, backslashes, symlinks and executables/scripts.
"""
from __future__ import annotations

import io
import json
import re
import stat
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from core.errors import NotFound, ValidationFailed
from core.skills import ID_RE, parse_skill, slugify

PACK_EXT = ".stardesk-pack"
MAX_ENTRIES = 300
MAX_FILE = 20 * 1024 * 1024
MAX_TOTAL = 60 * 1024 * 1024
TEMPLATE_EXT = {".docx", ".dotx", ".pptx", ".potx"}
BLOCKED_EXT = {".exe", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
               ".msi", ".msp", ".scr", ".dll", ".sys", ".py", ".pyc", ".pyw", ".sh", ".jar", ".lnk", ".reg", ".hta",
               ".cpl", ".appx", ".msix", ".docm", ".xlsm", ".pptm", ".dotm", ".potm"}
_DEVICES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_VER = re.compile(r"^\d+(\.\d+){0,3}$")


def _ver(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in str(v).split(".") if x.isdigit())


def _safe_name(name: str) -> str:
    """Raise if a zip entry name could escape the extraction folder (zip-slip)."""
    if not name or "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name) or "\x00" in name:
        raise ValidationFailed(f"Unsafe path in pack: {name!r}")
    parts = PurePosixPath(name).parts
    if any(p in ("..", "") for p in parts):
        raise ValidationFailed(f"Unsafe path in pack: {name!r}")
    # Windows: ':' would write an NTFS alternate data stream; device names open devices, not files
    if any(re.search(r'[:*?"<>|\x00-\x1f]', p) or p.split(".")[0].upper() in _DEVICES or p.endswith((" ", "."))
           for p in parts):
        raise ValidationFailed(f"Unsafe file name in pack: {name!r}")
    return name


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def read_pack(path: Path, app_version: str) -> dict[str, Any]:
    """Validate a pack and return its parsed content (nothing is written)."""
    p = Path(path)
    if not p.is_file():
        raise NotFound(f"Pack not found: {path}")
    if not zipfile.is_zipfile(p):
        raise ValidationFailed("This is not a Star Desk role pack (not a zip file)")
    with zipfile.ZipFile(p) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ValidationFailed(f"The pack has more than {MAX_ENTRIES} files")
        total = 0
        files: dict[str, bytes] = {}
        ignored: list[str] = []
        for info in infos:
            name = _safe_name(info.filename)
            if _is_symlink(info):
                raise ValidationFailed(f"The pack contains a link ({name}); links are not allowed")
            if info.is_dir():
                continue
            ext = PurePosixPath(name).suffix.lower()
            if ext in BLOCKED_EXT:
                raise ValidationFailed(f"The pack contains a program or script ({name}); packs may only contain "
                                       "skills, Word/PowerPoint templates and a memory note")
            if info.file_size > MAX_FILE:
                raise ValidationFailed(f"{name} is larger than {MAX_FILE // (1024 * 1024)} MB")
            total += info.file_size
            if total > MAX_TOTAL:
                raise ValidationFailed(f"The pack is larger than {MAX_TOTAL // (1024 * 1024)} MB")
            parts = PurePosixPath(name).parts
            allowed = (name == "manifest.json" or name == "memory_template.md"
                       or (len(parts) == 2 and parts[0] == "skills" and ext == ".md")
                       or (len(parts) == 2 and parts[0] == "templates" and ext in TEMPLATE_EXT))
            if not allowed:
                ignored.append(name)
                continue
            data = zf.read(info)
            if len(data) != info.file_size:
                raise ValidationFailed(f"{name} is damaged")
            files[name] = data
    if "manifest.json" not in files:
        raise ValidationFailed("The pack has no manifest.json")
    try:
        manifest = json.loads(files["manifest.json"].decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ValidationFailed("manifest.json is not valid JSON") from None
    if not isinstance(manifest, dict) or not str(manifest.get("name") or "").strip():
        raise ValidationFailed("manifest.json needs a 'name'")
    need = str(manifest.get("star_desk_min_version") or "0")
    if not _VER.match(need):
        raise ValidationFailed("manifest.json: star_desk_min_version must look like 1.8.0")
    if _ver(need) > _ver(app_version):
        raise ValidationFailed(f"This pack needs Star Desk {need} or newer (you have {app_version})")
    skills = []
    for name, data in sorted(files.items()):
        if not name.startswith("skills/"):
            continue
        sid = PurePosixPath(name).stem.lower()
        text = data.decode("utf-8", errors="replace")
        entry: dict[str, Any] = {"id": sid, "file": name, "text": text}
        if not ID_RE.match(sid):
            entry["error"] = "file name must be a-z, 0-9 and '-'"
        else:
            try:
                entry["name"] = parse_skill(sid, text).name
            except ValidationFailed as e:
                entry["error"] = e.message
        skills.append(entry)
    templates = [{"file": n, "name": PurePosixPath(n).name, "data": d} for n, d in sorted(files.items())
                 if n.startswith("templates/")]
    memory = files.get("memory_template.md")
    return {"manifest": {k: manifest.get(k) for k in ("name", "description", "role", "version",
                                                       "star_desk_min_version")},
            "skills": skills, "templates": templates,
            "memory_template": memory.decode("utf-8", errors="replace") if memory is not None else None,
            "ignored": ignored}


class PackService:
    def __init__(self, skills, memory, settings, packs_dir: Path, app_version: str):
        self.skills, self.memory, self.settings = skills, memory, settings
        self.dir = Path(packs_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.version = app_version

    # ---- export ----------------------------------------------------------
    def export(self, body: dict[str, Any]) -> dict[str, Any]:
        name = str(body.get("name") or "").strip()[:80]
        if not name:
            raise ValidationFailed("Give the pack a name")
        version = str(body.get("version") or "1.0.0").strip()
        if not _VER.match(version):
            raise ValidationFailed("Version must look like 1.0.0")
        ids = [str(s) for s in (body.get("skill_ids") or [])]
        if not ids:
            raise ValidationFailed("Pick at least one skill")
        out_dir = Path(str(body.get("output_dir") or "")).expanduser() if body.get("output_dir") else self.dir
        if not out_dir.is_dir():
            raise ValidationFailed("Pick a folder to save the pack in")
        buf = io.BytesIO()
        manifest: dict[str, Any] = {"name": name, "description": str(body.get("description") or "")[:500],
                                    "role": str(body.get("role") or "")[:80], "version": version,
                                    "star_desk_min_version": "1.8.0", "skills": [], "templates": [],
                                    "memory_template": False}
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for sid in ids:
                sk = self.skills.get(sid)  # NotFound for unknown ids
                if sk.get("error"):
                    raise ValidationFailed(f"Skill '{sid}' has an error: {sk['error']}")
                zf.writestr(f"skills/{sid}.md", sk["text"])
                manifest["skills"].append(sid)
            if body.get("include_brand_templates"):
                from core import brand

                for key in ("word_template_path", "ppt_template_path"):
                    p, _ = brand.file_for(self.settings, key)
                    if p is not None:
                        zf.write(p, f"templates/{p.name}")
                        manifest["templates"].append(p.name)
            ws_id = body.get("memory_workspace_id")
            if ws_id:
                ws = next((w for w in self.settings.workspaces() if w["id"] == ws_id), None)
                if not ws:
                    raise ValidationFailed("Unknown workspace")
                text = self.memory.get(ws["path"])["text"].strip()
                if text:
                    zf.writestr("memory_template.md", text + "\n")
                    manifest["memory_template"] = True
            zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        dest = out_dir / f"{slugify(name)}-{version}{PACK_EXT}"
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_bytes(buf.getvalue())
        tmp.replace(dest)
        return {"path": str(dest), "size_bytes": dest.stat().st_size, "manifest": manifest}

    # ---- import ----------------------------------------------------------
    def preview(self, path: str) -> dict[str, Any]:
        pack = read_pack(Path(path), self.version)
        existing = {s["id"] for s in self.skills.list()}
        return {"path": str(path), "manifest": pack["manifest"],
                "skills": [{"id": s["id"], "name": s.get("name"), "exists": s["id"] in existing,
                            **({"error": s["error"]} if "error" in s else {})} for s in pack["skills"]],
                "templates": [t["name"] for t in pack["templates"]],
                "memory_template": (pack["memory_template"] or "")[:1500] or None,
                "ignored": pack["ignored"]}

    def install(self, path: str, overwrite: bool = False, apply_templates: bool = False,
                memory_workspace_id: str | None = None) -> dict[str, Any]:
        pack = read_pack(Path(path), self.version)
        bad = [s for s in pack["skills"] if "error" in s]
        if bad:
            raise ValidationFailed("Skill " + ", ".join(f"{s['file']} ({s['error']})" for s in bad))
        ws = None
        if memory_workspace_id:
            ws = next((w for w in self.settings.workspaces() if w["id"] == memory_workspace_id), None)
            if not ws:
                raise ValidationFailed("Unknown workspace")
        installed = []
        for s in pack["skills"]:
            sid = s["id"]
            exists = any(x["id"] == sid for x in self.skills.list())
            if exists and overwrite:
                self.skills.update(sid, s["text"])
            else:
                if exists:
                    sid = self.skills.unique_id(sid)
                self.skills.create(s["text"], sid)
            installed.append(sid)
        slug = slugify(pack["manifest"]["name"] or "pack")
        tdir = self.dir / slug / "templates"
        saved: list[str] = []
        if pack["templates"]:
            tdir.mkdir(parents=True, exist_ok=True)
            for t in pack["templates"]:
                dest = tdir / t["name"]  # name is a validated single path segment
                dest.write_bytes(t["data"])
                saved.append(str(dest))
        brand_set = []
        if apply_templates and saved:
            patch: dict[str, str] = {}
            for p in saved:
                ext = Path(p).suffix.lower()
                if ext in (".docx", ".dotx") and "word_template_path" not in patch:
                    patch["word_template_path"] = p
                elif ext in (".pptx", ".potx") and "ppt_template_path" not in patch:
                    patch["ppt_template_path"] = p
            if patch:
                self.settings.update({"brand": patch})
                brand_set = sorted(patch)
        memory_done = False
        if ws is not None and pack["memory_template"]:
            cur = self.memory.get(ws["path"])["text"].strip()
            text = pack["memory_template"].strip()
            if cur:
                text = f"{cur}\n\n## From role pack: {pack['manifest']['name']}\n{text}"
            self.memory.put(ws["path"], text)
            memory_done = True
        (self.dir / slug).mkdir(parents=True, exist_ok=True)
        (self.dir / slug / "manifest.json").write_text(
            json.dumps({**pack["manifest"], "installed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "skills": installed}, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"manifest": pack["manifest"], "skills": installed, "templates": saved, "brand": brand_set,
                "memory": memory_done, "ignored": pack["ignored"]}
