"""1-click redacted support bundle (SPEC §24.4).

The zip holds what support needs to diagnose a problem and nothing that identifies the user or unlocks an account:
no API keys or DPAPI blobs, no MCP secrets, Windows user names replaced by ``<USER>``, e-mail addresses and the
usual Indian PII (PAN, Aadhaar, cards, bank accounts, phones) replaced by their category.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from security import pii_guard as pii

LOG_TAIL_LINES = 2000
FAILED_AUDIT_ROWS = 20
SECRET_KEY_RE = re.compile(r"(key|token|secret|password|passwd|pwd|auth|credential|cookie|bearer|dpapi)", re.I)
_WIN_USER = re.compile(r"(?i)([A-Z]:[\\/]+Users[\\/]+)([^\\/:*?\"<>|\r\n]+)")
_UNIX_USER = re.compile(r"(/(?:home|Users)/)([^/\s\"']+)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BEARER = re.compile(r"(?i)\b(bearer|x-cowork-token|api[_-]?key|authorization)(\s*[:=]\s*|\s+)([^\s\"',;]{6,})")
_SK = re.compile(r"\b(sk-[A-Za-z0-9_-]{8,}|sk-ant-[A-Za-z0-9_-]{8,}|hf_[A-Za-z0-9]{10,}|gh[pousr]_[A-Za-z0-9]{10,})")
REDACTED = "<redacted>"


def redact(text: str, extra_names: list[str] | None = None) -> str:
    """Mask user names in paths, credentials that slipped into logs, e-mails and PII."""
    if not text:
        return text
    t = _WIN_USER.sub(r"\1<USER>", text)
    t = _UNIX_USER.sub(r"\1<USER>", t)
    t = _BEARER.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", t)
    t = _SK.sub(REDACTED, t)
    for name in extra_names or []:
        if name and len(name) >= 3:
            t = re.sub(rf"(?i)(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", "<USER>", t)
    t = _EMAIL.sub("<EMAIL>", t)
    findings = pii.detect(t, contacts=True)
    if findings:
        out, pos = [], 0
        for f in findings:
            out.append(t[pos:f.start])
            out.append(f"<{f.category}>")
            pos = f.end
        out.append(t[pos:])
        t = "".join(out)
    return t


def sanitize(obj: Any) -> Any:
    """Drop secret-looking values anywhere in a JSON structure (keys stay, values become <redacted>)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ("secrets",):
                out[k] = {p: REDACTED for p in (v or {})} if isinstance(v, dict) else REDACTED
            elif k in ("env", "headers") and isinstance(v, dict):  # MCP server env vars / HTTP headers
                out[k] = {ek: REDACTED for ek in v}
            elif SECRET_KEY_RE.search(str(k)) and isinstance(v, str) and v:
                out[k] = REDACTED
            else:
                out[k] = sanitize(v)
        return out
    if isinstance(obj, list):
        return [sanitize(x) for x in obj]
    return obj


def tail_lines(path: Path, n: int = LOG_TAIL_LINES, max_bytes: int = 8 * 1024 * 1024) -> str:
    if not path.exists():
        return ""
    size = path.stat().st_size
    with open(path, "rb") as f:
        f.seek(max(0, size - max_bytes))
        data = f.read().decode("utf-8", errors="replace")
    return "\n".join(data.splitlines()[-n:])


def user_names() -> list[str]:
    names = set()
    for v in (os.environ.get("USERNAME"), os.environ.get("USER")):
        if v:
            names.add(v)
    try:
        names.add(getpass.getuser())
    except Exception:
        pass
    try:
        names.add(Path.home().name)
    except Exception:
        pass
    return sorted(n for n in names if n and n.lower() not in ("root", "user", "admin", "administrator"))


def build(c: Any, doctor_report: dict, system_info: dict, out_dir: Path | None = None) -> Path:
    """Write ``stardesk-support-<stamp>.zip`` (in %TEMP% by default) and return its path."""
    from core.paths import logs_dir

    names = user_names()
    out_dir = Path(out_dir or tempfile.gettempdir())
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / f"stardesk-support-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    logs = logs_dir()

    def dump(o: Any) -> str:
        return redact(json.dumps(o, indent=2, ensure_ascii=False, default=str), names)

    config = sanitize(c.settings.data)
    mcp_path = Path(c.data_path) / "mcp_servers.json"
    if mcp_path.exists():
        try:
            config["mcp_servers"] = sanitize(json.loads(mcp_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            config["mcp_servers"] = "unreadable"
    failed = c.agent.audit.failed(FAILED_AUDIT_ROWS)
    files = {
        "doctor.json": dump(doctor_report),
        "system_info.json": dump(system_info),
        "config_sanitized.json": dump(config),
        "backend.jsonl": redact(tail_lines(logs / "backend.jsonl"), names),
        "llama.log": redact(tail_lines(logs / "llama.log"), names),
        "audit_failed.json": dump(failed),
        "README.txt": ("Star Desk support bundle\n\nCreated " + time.strftime("%Y-%m-%d %H:%M:%S") + ".\n"
                       "API keys, secrets and MCP environment values were removed. User names in paths, e-mail "
                       "addresses and personal numbers (PAN, Aadhaar, cards, bank accounts, phones) were replaced "
                       "by placeholders such as <USER> and <EMAIL>. No documents are included.\n"),
    }
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return dest
