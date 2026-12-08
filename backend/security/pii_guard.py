"""Cloud-mode PII / sensitive data guard (SPEC §22.1).

Runs only when ``llm.mode == "cloud"``. Everything here is local regex + checksum work: no network.

* ``detect(text)`` finds PAN, Aadhaar (Verhoeff), passport numbers, payment cards (Luhn), IFSC codes,
  bank account numbers (next to an account keyword) and, when enabled, e-mail addresses and phone numbers.
* ``Vault`` keeps a per-chat map of reversible placeholders (``[PAN_1]`` ↔ the real value). ``mask``
  replaces values before text leaves the PC; ``unmask`` puts them back in the model's answer and in the
  arguments of the tools it calls, so files are written with the real values and the chat shows them.
* ``GuardedModel`` wraps a LangChain chat model: every message sent to the cloud API is masked and the
  reply is unmasked. The system prompt, attached-file previews and tool output all pass through it.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Any, Callable, Iterable

# ---------------------------------------------------------------------------
# checksums
# ---------------------------------------------------------------------------
_V_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
        [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
        [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
        [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_V_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
        [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
        [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]


def verhoeff_ok(digits: str) -> bool:
    if not digits.isdigit():
        return False
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _V_D[c][_V_P[i % 8][int(ch)]]
    return c == 0


def luhn_ok(digits: str) -> bool:
    if not digits.isdigit() or len(digits) < 2:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


# ---------------------------------------------------------------------------
# detection
# ---------------------------------------------------------------------------
CATEGORIES = {
    "PAN": "PAN", "AADHAAR": "Aadhaar", "PASSPORT": "Passport", "CARD": "Card number",
    "BANK_ACCOUNT": "Bank account", "IFSC": "IFSC code", "EMAIL": "Email", "PHONE": "Phone",
}
CONTACT = {"EMAIL", "PHONE"}

_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{3}[ABCFGHLJPTK][A-Z]\d{4}[A-Z](?![A-Za-z0-9])")
_AADHAAR = re.compile(r"(?<![\d])[2-9]\d{3}([ -]?)\d{4}\1\d{4}(?![\d])")
_CARD = re.compile(r"(?<![\d])(?:\d[ -]?){12,18}\d(?![\d])")
_IFSC = re.compile(r"(?<![A-Za-z0-9])[A-Z]{4}0[A-Z0-9]{6}(?![A-Za-z0-9])")
_PASSPORT = re.compile(r"(?<![A-Za-z0-9])[A-PR-WY][1-9]\d{6}(?![A-Za-z0-9])")
_PASSPORT_KW = re.compile(r"passport", re.IGNORECASE)
_ACCOUNT = re.compile(r"(?<![\d])\d{9,18}(?![\d])")
_ACCOUNT_KW = re.compile(r"\b(a/?c|acc(?:oun)?t|acct|bank|account\s*(?:no|number|#))\b", re.IGNORECASE)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_PHONE = re.compile(r"(?<![\w+])(?:(?:\+91|0091)[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\d)"
                    r"|(?<![\w+])\+\d{1,3}[ -]?\(?\d{1,4}\)?(?:[ -]?\d{2,4}){2,4}(?!\d)")
_PLACEHOLDER = re.compile(r"\[([A-Z_]+)_(\d+)\]")


@dataclass
class Finding:
    category: str
    value: str
    start: int
    end: int


def _near(text: str, start: int, end: int, kw: re.Pattern, window: int = 40) -> bool:
    return bool(kw.search(text[max(0, start - window):start])) or bool(kw.search(text[end:end + 12]))


def detect(text: str, contacts: bool = True, allowed_domains: Iterable[str] = ()) -> list[Finding]:
    """All sensitive values in ``text``, earliest first, without overlaps."""
    if not text or not isinstance(text, str):
        return []
    allowed = {d.lower().lstrip("@").strip() for d in allowed_domains if d and d.strip()}
    found: list[Finding] = []

    def add(cat: str, m: re.Match) -> None:
        found.append(Finding(cat, m.group(0), m.start(), m.end()))

    for m in _PAN.finditer(text):
        add("PAN", m)
    for m in _AADHAAR.finditer(text):
        if verhoeff_ok(_digits(m.group(0))):
            add("AADHAAR", m)
    for m in _CARD.finditer(text):
        d = _digits(m.group(0))
        if 13 <= len(d) <= 19 and d[0] in "3456" and luhn_ok(d):
            add("CARD", m)
    for m in _IFSC.finditer(text):
        add("IFSC", m)
    for m in _PASSPORT.finditer(text):
        if _near(text, m.start(), m.end(), _PASSPORT_KW, 60):
            add("PASSPORT", m)
    for m in _ACCOUNT.finditer(text):
        if _near(text, m.start(), m.end(), _ACCOUNT_KW):
            add("BANK_ACCOUNT", m)
    if contacts:
        for m in _EMAIL.finditer(text):
            dom = m.group(1).lower()
            if not any(dom == a or dom.endswith("." + a) for a in allowed):
                add("EMAIL", m)
        for m in _PHONE.finditer(text):
            if len(_digits(m.group(0))) >= 10:
                add("PHONE", m)
    # earliest first; on overlap keep the earlier-listed (more specific) category, then the longer match
    order = list(CATEGORIES)
    found.sort(key=lambda f: (f.start, order.index(f.category), -(f.end - f.start)))
    out: list[Finding] = []
    for f in found:
        if out and f.start < out[-1].end:
            prev = out[-1]
            if order.index(f.category) < order.index(prev.category) and f.end >= prev.end:
                out[-1] = f
            continue
        out.append(f)
    return [f for f in out if not _PLACEHOLDER.fullmatch(f.value)]


def counts(findings: Iterable[Finding]) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in findings:
        out[f.category] = out.get(f.category, 0) + 1
    return out


def labels(c: dict[str, int]) -> list[dict]:
    return [{"category": k, "label": CATEGORIES.get(k, k), "count": v} for k, v in c.items()]


# ---------------------------------------------------------------------------
# reversible masking
# ---------------------------------------------------------------------------
class Vault:
    """Placeholder ↔ value map for one chat. ``exempt`` values were approved with "Send anyway"."""

    def __init__(self, entries: dict[str, tuple[str, str]] | None = None, exempt: Iterable[str] = (),
                 persist: Callable[[str, str, str], None] | None = None,
                 persist_exempt: Callable[[str], None] | None = None):
        self.by_placeholder: dict[str, str] = {}
        self.by_value: dict[str, str] = {}
        self.next: dict[str, int] = {}
        self.exempt: set[str] = set(exempt)
        self._persist = persist
        self._persist_exempt = persist_exempt
        self._lock = threading.Lock()
        for ph, (cat, value) in (entries or {}).items():
            self._remember(ph, cat, value)

    def _remember(self, ph: str, cat: str, value: str) -> None:
        self.by_placeholder[ph] = value
        self.by_value[value] = ph
        m = _PLACEHOLDER.fullmatch(ph)
        if m:
            self.next[cat] = max(self.next.get(cat, 0), int(m.group(2)))

    def placeholder(self, cat: str, value: str) -> tuple[str, bool]:
        with self._lock:
            if value in self.by_value:
                return self.by_value[value], False
            n = self.next.get(cat, 0) + 1
            ph = f"[{cat}_{n}]"
            self._remember(ph, cat, value)
        if self._persist:
            self._persist(ph, cat, value)
        return ph, True

    def allow(self, values: Iterable[str]) -> None:
        for v in values:
            if v not in self.exempt:
                self.exempt.add(v)
                if self._persist_exempt:
                    self._persist_exempt(v)

    def unmask(self, text: str) -> str:
        if not text or "[" not in text:
            return text
        return _PLACEHOLDER.sub(lambda m: self.by_placeholder.get(m.group(0), m.group(0)), text)


@dataclass
class MaskResult:
    text: str
    findings: list[Finding]
    new: dict[str, int]


def mask(text: str, vault: Vault, contacts: bool = True, allowed_domains: Iterable[str] = ()) -> MaskResult:
    findings = [f for f in detect(text, contacts, allowed_domains) if f.value not in vault.exempt]
    if not findings:
        return MaskResult(text, [], {})
    parts: list[str] = []
    pos = 0
    new: dict[str, int] = {}
    for f in findings:
        ph, created = vault.placeholder(f.category, f.value)
        if created:
            new[f.category] = new.get(f.category, 0) + 1
        parts.append(text[pos:f.start])
        parts.append(ph)
        pos = f.end
    parts.append(text[pos:])
    return MaskResult("".join(parts), findings, new)


class StreamUnmasker:
    """Unmasks streamed text: holds back a possible half-received ``[PLACEHOLDER_1]`` until it is complete."""

    def __init__(self, vault: Vault):
        self.vault = vault
        self.held = ""

    def push(self, text: str) -> str:
        buf = self.held + text
        i = buf.rfind("[")
        if i != -1 and "]" not in buf[i:] and len(buf) - i < 24 and re.fullmatch(r"\[[A-Z_]*\d*", buf[i:]):
            self.held, buf = buf[i:], buf[:i]
        else:
            self.held = ""
        return self.vault.unmask(buf)

    def flush(self) -> str:
        out, self.held = self.vault.unmask(self.held), ""
        return out


# ---------------------------------------------------------------------------
# guarded chat model
# ---------------------------------------------------------------------------
def _map_strings(obj: Any, fn: Callable[[str], str]) -> Any:
    if isinstance(obj, str):
        return fn(obj)
    if isinstance(obj, list):
        return [_map_strings(v, fn) for v in obj]
    if isinstance(obj, dict):
        return {k: _map_strings(v, fn) for k, v in obj.items()}
    return obj


class Guard:
    """Masking state for one run: the chat's vault plus counts of what was masked in this run."""

    def __init__(self, vault: Vault, contacts: bool = True, allowed_domains: Iterable[str] = ()):
        self.vault = vault
        self.contacts = contacts
        self.allowed = list(allowed_domains)
        self._seen: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    @property
    def masked(self) -> dict[str, int]:
        """Distinct values masked during this run, per category."""
        out: dict[str, int] = {}
        for cat, _ in sorted(self._seen):
            out[cat] = out.get(cat, 0) + 1
        return out

    def mask_text(self, text: str) -> str:
        r = mask(text, self.vault, self.contacts, self.allowed)
        if r.findings:
            with self._lock:
                self._seen.update((f.category, f.value) for f in r.findings)
        return r.text

    def mask_content(self, content: Any) -> Any:
        if isinstance(content, str):
            return self.mask_text(content)
        if isinstance(content, list):
            out = []
            for block in content:
                if isinstance(block, dict) and isinstance(block.get("text"), str):
                    block = {**block, "text": self.mask_text(block["text"])}
                elif isinstance(block, str):
                    block = self.mask_text(block)
                out.append(block)
            return out
        return content

    def mask_message(self, m: Any) -> Any:
        update: dict[str, Any] = {"content": self.mask_content(getattr(m, "content", ""))}
        calls = getattr(m, "tool_calls", None)
        if calls:
            update["tool_calls"] = [{**c, "args": _map_strings(c.get("args") or {}, self.mask_text)} for c in calls]
        try:
            return m.model_copy(update=update)
        except Exception:
            return m

    def unmask_message(self, m: Any) -> Any:
        if not hasattr(m, "content"):
            return m
        content = m.content
        if isinstance(content, str):
            content = self.vault.unmask(content)
        elif isinstance(content, list):
            content = _map_strings(content, self.vault.unmask)
        update: dict[str, Any] = {"content": content}
        calls = getattr(m, "tool_calls", None)
        if calls:
            update["tool_calls"] = [{**c, "args": _map_strings(c.get("args") or {}, self.vault.unmask)}
                                    for c in calls]
        try:
            return m.model_copy(update=update)
        except Exception:
            return m


class GuardedModel:
    """Masks every message sent to a cloud chat model and unmasks its reply."""

    def __init__(self, inner: Any, guard: Guard):
        self.inner = inner
        self.guard = guard

    def bind_tools(self, tools: Any, **kw: Any) -> "GuardedModel":
        return GuardedModel(self.inner.bind_tools(tools, **kw), self.guard)

    def _prep(self, msgs: Any) -> Any:
        if isinstance(msgs, str):
            return self.guard.mask_text(msgs)
        return [self.guard.mask_message(m) for m in msgs]

    def invoke(self, msgs: Any, config: Any = None, **kw: Any) -> Any:
        return self.guard.unmask_message(self.inner.invoke(self._prep(msgs), config, **kw))

    def __getattr__(self, name: str) -> Any:  # model_name etc.
        return getattr(self.inner, name)


def settings_of(settings: Any) -> dict:
    """Effective PII settings (mode warn|auto_mask|off, contacts toggle, allowed e-mail domains)."""
    mode = settings.get("pii.mode") or "warn"
    if mode not in ("warn", "auto_mask", "off"):
        mode = "warn"
    return {"mode": mode, "contacts": bool(settings.get("pii.contacts", True)),
            "allowed_email_domains": [str(d) for d in (settings.get("pii.allowed_email_domains") or [])]}


def active(settings: Any) -> bool:
    return settings.get("llm.mode") == "cloud" and settings_of(settings)["mode"] != "off"
