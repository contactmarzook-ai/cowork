"""API-key protection with Windows DPAPI (SPEC §9.4).

On Windows keys are encrypted for the current user with ``CryptProtectData``. On other
platforms (dev/CI only) they are stored base64-encoded with a ``plain:`` prefix.
"""
from __future__ import annotations

import base64
import logging
import re

from core.paths import IS_WINDOWS

log = logging.getLogger(__name__)
_ENTROPY = b"CoworkDesktop/v1"  # keep: changing it would make saved API keys unreadable


def protect(secret: str) -> str:
    data = secret.encode("utf-8")
    if IS_WINDOWS:
        try:
            import win32crypt  # type: ignore

            blob = win32crypt.CryptProtectData(data, "cowork", _ENTROPY, None, None, 0)
            return "dpapi:" + base64.b64encode(blob).decode()
        except Exception:  # pragma: no cover - windows only
            log.exception("DPAPI unavailable; storing key unencrypted")
    else:
        log.warning("Storing API key without OS encryption (non-Windows dev mode)")
    return "plain:" + base64.b64encode(data).decode()


def unprotect(stored: str | None) -> str | None:
    if not stored:
        return None
    kind, _, payload = stored.partition(":")
    raw = base64.b64decode(payload)
    if kind == "dpapi":  # pragma: no cover - windows only
        import win32crypt  # type: ignore

        _desc, data = win32crypt.CryptUnprotectData(raw, _ENTROPY, None, None, 0)
        return data.decode("utf-8")
    if kind == "plain":
        return raw.decode("utf-8")
    return None


def mask(secret: str | None) -> str | None:
    if not secret:
        return None
    if len(secret) <= 8:
        return "…" + secret[-2:]
    return secret[:3] + "…" + secret[-4:]


_KEY_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]+")


class RedactFilter(logging.Filter):
    """Strip anything that looks like an API key from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        red = _KEY_RE.sub(r"\1…[redacted]", msg)
        if red != msg:
            record.msg, record.args = red, ()
        return True
