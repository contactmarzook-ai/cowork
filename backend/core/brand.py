"""Brand Kit: company letterhead, master deck, logo and email signature applied by default (SPEC §21.3)."""
from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

from core.errors import ValidationFailed

FILE_FIELDS: dict[str, tuple[set[str], str]] = {
    "word_template_path": ({".docx", ".dotx"}, "a Word .docx/.dotx letterhead"),
    "ppt_template_path": ({".pptx", ".potx"}, "a PowerPoint .pptx/.potx master deck"),
    "logo_path": ({".png", ".jpg", ".jpeg"}, "a .png/.jpg logo"),
}
FIELDS = (*FILE_FIELDS, "email_signature")
MAX_LOGO_BYTES = 5 * 1024 * 1024
MAX_SIGNATURE = 10_000
_HTML_RE = re.compile(r"<(p|br|div|table|b|i|u|ul|ol|li|span|a|strong|em|font|img|html)\b", re.I)


def brand(settings) -> dict[str, Any]:
    b = settings.get("brand", {}) or {}
    return {k: b.get(k) or None for k in FIELDS}


def public(settings) -> dict[str, Any]:
    b = brand(settings)
    return {**b, "exists": {k: bool(b[k]) and Path(b[k]).is_file() for k in FILE_FIELDS}}


def validate(body: dict[str, Any]) -> dict[str, Any]:
    """Clean a PUT /api/brand body; '' / None clears a field. Raises ValidationFailed with a helpful message."""
    out: dict[str, Any] = {}
    for key, (exts, label) in FILE_FIELDS.items():
        if key not in body:
            continue
        raw = (body.get(key) or "").strip().strip('"')
        if not raw:
            out[key] = None
            continue
        p = Path(raw).expanduser()
        if p.suffix.lower() not in exts:
            raise ValidationFailed(f"{key.replace('_', ' ')} must be {label}")
        if not p.is_file():
            raise ValidationFailed(f"File not found: {p}")
        if key == "logo_path" and p.stat().st_size > MAX_LOGO_BYTES:
            raise ValidationFailed("The logo is larger than 5 MB")
        out[key] = str(p.resolve())
    if "email_signature" in body:
        sig = (body.get("email_signature") or "").replace("\r\n", "\n").strip()
        if len(sig) > MAX_SIGNATURE:
            raise ValidationFailed("The signature is longer than 10,000 characters")
        out["email_signature"] = sig or None
    return out


def file_for(settings, key: str) -> tuple[Path | None, str | None]:
    """(path, note): the saved brand file if it is usable, else a note on why it was skipped."""
    raw = brand(settings).get(key)
    if not raw:
        return None, None
    p = Path(raw)
    exts = FILE_FIELDS[key][0]
    if not p.is_file():
        return None, f"Brand Kit {key.replace('_path', '').replace('_', ' ')} not found ({p.name}) — skipped"
    if p.suffix.lower() not in exts:
        return None, f"Brand Kit file {p.name} has the wrong type — skipped"
    return p, None


def is_html(text: str) -> bool:
    return bool(_HTML_RE.search(text or ""))


def _plain(sig: str) -> str:
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", sig)
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(t)).strip()


def _sig_key(text: str) -> str:
    return re.sub(r"\s+", " ", _plain(text)).strip().lower()


def apply_signature(body: str, signature: str | None) -> str:
    """Append the signature unless the body already ends with / contains it."""
    if not signature or not signature.strip():
        return body
    if _sig_key(signature) and _sig_key(signature) in _sig_key(body):
        return body
    if is_html(body):
        sig_html = signature if is_html(signature) else html.escape(signature).replace("\n", "<br>")
        m = re.search(r"(?i)</body>", body)
        if m:
            return body[:m.start()] + "<br><br>" + sig_html + body[m.start():]
        return body.rstrip() + "<br><br>" + sig_html
    return body.rstrip() + "\n\n" + _plain(signature)
