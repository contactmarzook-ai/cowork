"""Drive desktop apps through Windows UI Automation (SPEC §38.3).

A window is read as text (its accessibility tree), so a text-only local model can work any app: list windows, read
one as numbered elements, then click / type / press keys on those numbers. Off by default. Every action asks first
(Tier 3, cannot be undone) unless the app is trusted (Tier 2). Security prompts, terminals, password managers and
Star Desk itself are never listed or touched, and password fields are never read or typed into.

Backends: ``uiautomation`` on Windows; a demo app ("Demo Ledger") elsewhere or with ``COWORK_DEMO_DESKTOP=1``
(tests, CI, screenshots).
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from core import online
from core.paths import IS_WINDOWS, data_dir
from tools.base import ToolContext, ToolResult, tool

MAX_ELEMENTS = 250
SETTLE_S = 0.4
FIXED_BLOCK = {
    "consent.exe", "credentialuibroker.exe", "logonui.exe", "sechealthui.exe", "securityhealthsystray.exe",
    "cmd.exe", "powershell.exe", "powershell_ise.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe",
    "openconsole.exe", "wsl.exe", "bash.exe", "regedit.exe", "mmc.exe", "taskmgr.exe", "keepass.exe",
    "keepassxc.exe", "1password.exe", "bitwarden.exe", "lastpass.exe", "dashlane.exe", "star desk.exe",
    "stardesk.exe", "cowork-backend.exe", "lsass.exe", "winlogon.exe",
}
NAMED_KEYS = {
    "enter": "ENTER", "return": "ENTER", "tab": "TAB", "esc": "ESC", "escape": "ESC", "space": "SPACE",
    "backspace": "BACK", "delete": "DELETE", "del": "DELETE", "home": "HOME", "end": "END", "pageup": "PGUP",
    "pagedown": "PGDN", "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "insert": "INSERT",
    **{f"f{i}": f"F{i}" for i in range(1, 13)},
}
MODIFIERS = {"ctrl": "CTRL", "control": "CTRL", "alt": "ALT", "shift": "SHIFT", "win": "WIN"}


@dataclass
class Win:
    handle: int
    title: str
    app: str
    pid: int = 0


@dataclass
class Elem:
    id: int
    type: str
    name: str
    value: Optional[str] = None
    password: bool = False
    enabled: bool = True
    depth: int = 0
    ref: Any = None  # backend path to find it again
    aid: str = ""

    def line(self) -> str:
        s = "  " * min(self.depth, 6) + f"[{self.id}] {self.type}"
        if self.name:
            s += f' "{self.name[:80]}"'
        if self.password:
            s += " (password field)"
        elif self.value not in (None, ""):
            s += f' = "{str(self.value)[:80]}"'
        if not self.enabled:
            s += " (disabled)"
        return s


class DesktopError(Exception):
    pass


# ---------------------------------------------------------------------------
# keys: "Ctrl+Shift+S" → (["CTRL", "SHIFT"], "S")
# ---------------------------------------------------------------------------
def parse_keys(spec: str) -> list[tuple[list[str], str]]:
    """One or more combos separated by spaces or commas, e.g. "Ctrl+S", "Alt+F, Down, Enter"."""
    combos = []
    for part in re.split(r"[,\s]+", spec.strip()):
        if not part:
            continue
        bits = [b for b in part.split("+") if b]
        if not bits:
            raise DesktopError(f"Not a key: '{part}'")
        mods, key = [], bits[-1]
        for m in bits[:-1]:
            if m.lower() not in MODIFIERS:
                raise DesktopError(f"Unknown modifier '{m}' (use Ctrl, Alt, Shift, Win)")
            mods.append(MODIFIERS[m.lower()])
        k = key.lower()
        if k in NAMED_KEYS:
            key = NAMED_KEYS[k]
        elif len(key) == 1 and key.isprintable():
            key = key.upper()
        else:
            raise DesktopError(f"Unknown key '{key}' (letters, digits, Enter, Tab, Esc, F1–F12, arrows, …)")
        if "WIN" in mods and key in ("L", "R"):
            raise DesktopError("Win+L and Win+R are not allowed")
        combos.append((mods, key))
    if not combos or len(combos) > 20:
        raise DesktopError("Give 1–20 key combinations")
    return combos


# ---------------------------------------------------------------------------
# demo backend: an in-memory "Demo Ledger" app (tests, CI, screenshots)
# ---------------------------------------------------------------------------
class DemoBackend:
    name = "demo"

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.vals = {"vendor": "", "amount": "", "password": "hunter2"}
        self.status = "Ready"
        self.rows = ["INV-001  Acme Traders  12,500", "INV-002  Bharat Supplies  8,200"]
        self.focus = "Vendor"
        self.wins = [Win(1001, "Demo Ledger — Invoices", "demoledger.exe", 4242),
                     Win(1002, "Password Safe", "keepass.exe", 77)]
        self.extra: dict[int, dict] = {}

    def windows(self) -> list[Win]:
        return list(self.wins)

    def _tree(self, handle: int) -> list[tuple[int, str, str, Optional[str], bool, str]]:
        if handle == 1001:
            t = [(0, "Window", "Demo Ledger — Invoices", None, False, "main"),
                 (1, "MenuBar", "Application", None, False, "menubar"),
                 (2, "MenuItem", "File", None, False, "file"), (2, "MenuItem", "Edit", None, False, "edit"),
                 (1, "Edit", "Vendor", self.vals["vendor"], False, "vendor"),
                 (1, "Edit", "Amount", self.vals["amount"], False, "amount"),
                 (1, "Edit", "Password", self.vals["password"], True, "password"),
                 (1, "Button", "Save", None, False, "save"), (1, "Button", "Clear", None, False, "clear"),
                 (1, "Text", f"Status: {self.status}", None, False, "status"),
                 (1, "List", "Invoices", None, False, "list")]
            t += [(2, "ListItem", r, None, False, f"row{i}") for i, r in enumerate(self.rows)]
            return t
        if handle in self.extra:
            return [(0, "Window", self.extra[handle]["title"], None, False, "main"),
                    (1, "Document", "Text editor", self.extra[handle]["text"], False, "doc")]
        if handle == 1002:
            return [(0, "Window", "Password Safe", None, False, "main")]
        raise DesktopError("That window is gone")

    def read(self, handle: int, limit: int) -> list[Elem]:
        return [Elem(id=i + 1, type=t, name=n, value=v, password=pw, depth=d, ref=aid, aid=aid)
                for i, (d, t, n, v, pw, aid) in enumerate(self._tree(handle)[:limit])]

    def activate(self, handle: int) -> None:
        self._tree(handle)

    def foreground_app(self) -> str:
        return "demoledger.exe"

    def find(self, handle: int, elem: Elem) -> Any:
        if not any(aid == elem.ref for *_, aid in self._tree(handle)):
            raise DesktopError("stale")
        return elem.ref

    def click(self, handle: int, ref: Any, double: bool = False, right: bool = False) -> None:
        if handle != 1001:
            return
        if ref in ("vendor", "amount"):
            self.focus = ref.capitalize()
        elif ref == "save":
            self._save()
        elif ref == "clear":
            self.vals.update(vendor="", amount="")
            self.status = "Cleared"

    def _save(self) -> None:
        if not self.vals["vendor"] or not self.vals["amount"]:
            self.status = "Vendor and amount are required"
            return
        self.rows.append(f"INV-{len(self.rows) + 1:03d}  {self.vals['vendor']}  {self.vals['amount']}")
        self.status = f"Saved {self.vals['vendor']}"

    def type(self, handle: int, ref: Any, text: str, enter: bool) -> None:
        if handle in self.extra:
            self.extra[handle]["text"] += text
            return
        target = ref or self.focus.lower()
        if target not in ("vendor", "amount"):
            raise DesktopError("This element does not take text")
        self.vals[target] = text
        self.focus = target.capitalize()
        if enter:
            self._save()

    def keys(self, handle: int, combos: list[tuple[list[str], str]]) -> None:
        for mods, key in combos:
            if handle == 1001 and mods == ["CTRL"] and key == "S":
                self._save()
            elif handle == 1001 and key == "TAB":
                self.focus = "Amount" if self.focus == "Vendor" else "Vendor"

    def launch(self, name: str) -> str:
        if name.lower() not in ("notepad", "notepad.exe"):
            raise DesktopError(f"No app called '{name}' in the Start menu")
        h = 2000 + len(self.extra)
        self.extra[h] = {"title": "Untitled - Notepad", "text": ""}
        self.wins.append(Win(h, "Untitled - Notepad", "notepad.exe", 9000 + h))
        return "Notepad"

    def focused(self, handle: int) -> str:
        return self.focus if handle == 1001 else ""

    def screenshot(self, handle: int, path: Path) -> None:
        from PIL import Image, ImageDraw

        lines = [e.line() for e in self.read(handle, 40)]
        img = Image.new("RGB", (640, 24 + 18 * len(lines)), "white")
        d = ImageDraw.Draw(img)
        for i, ln in enumerate(lines):
            d.text((12, 12 + 18 * i), ln, fill="black")
        img.save(path)


# ---------------------------------------------------------------------------
# Windows UI Automation backend
# ---------------------------------------------------------------------------
class UIABackend:  # pragma: no cover - needs a Windows desktop
    name = "uiautomation"

    def __init__(self) -> None:
        import uiautomation as auto  # noqa: F401

        self.auto = auto

    def _ctx(self):
        return self.auto.UIAutomationInitializerInThread()

    @staticmethod
    def _exe(pid: int) -> str:
        try:
            import psutil

            return psutil.Process(pid).name().lower()
        except Exception:
            return ""

    def windows(self) -> list[Win]:
        with self._ctx():
            out = []
            for c in self.auto.GetRootControl().GetChildren():
                try:
                    if not c.Name or c.IsOffscreen:
                        continue
                    out.append(Win(int(c.NativeWindowHandle), c.Name, self._exe(c.ProcessId), int(c.ProcessId)))
                except Exception:
                    continue
            return out

    def _window(self, handle: int):
        c = self.auto.ControlFromHandle(handle)
        if c is None:
            raise DesktopError("That window is gone")
        return c

    def read(self, handle: int, limit: int) -> list[Elem]:
        with self._ctx():
            win = self._window(handle)
            out: list[Elem] = []
            for ctrl, depth in self.auto.WalkControl(win, includeTop=True, maxDepth=12):
                if len(out) >= limit:
                    break
                try:
                    if ctrl.IsOffscreen and depth > 0:
                        continue
                    pw = bool(getattr(ctrl, "IsPassword", False))
                    val = None
                    if not pw:
                        try:
                            vp = ctrl.GetPattern(self.auto.PatternId.ValuePattern)
                            val = vp.Value if vp else None
                        except Exception:
                            val = None
                    out.append(Elem(id=len(out) + 1, type=ctrl.ControlTypeName.replace("Control", ""),
                                    name=ctrl.Name or "", value=val, password=pw, enabled=bool(ctrl.IsEnabled),
                                    depth=depth, ref=self._path(win, ctrl), aid=ctrl.AutomationId or ""))
                except Exception:
                    continue
            return out

    def _path(self, win, ctrl) -> list[tuple[str, str, str, int]]:
        chain = []
        c = ctrl
        while c is not None and not self.auto.ControlsAreSame(c, win):
            parent = c.GetParentControl()
            if parent is None:
                break
            same = [s for s in parent.GetChildren() if s.ControlType == c.ControlType]
            idx = next((i for i, s in enumerate(same) if self.auto.ControlsAreSame(s, c)), 0)
            chain.append((c.ControlTypeName, c.Name or "", c.AutomationId or "", idx))
            c = parent
        return list(reversed(chain))

    def _resolve(self, win, path):
        c = win
        for ctype, name, aid, idx in path:
            kids = [k for k in c.GetChildren() if k.ControlTypeName == ctype]
            match = [k for k in kids if (aid and k.AutomationId == aid) or (not aid and (k.Name or "") == name)]
            nxt = match[0] if len(match) == 1 else (kids[idx] if idx < len(kids) else (match[0] if match else None))
            if nxt is None:
                raise DesktopError("stale")
            c = nxt
        return c

    def find(self, handle: int, elem: Elem) -> Any:
        with self._ctx():
            self._resolve(self._window(handle), elem.ref)
        return elem.ref

    def activate(self, handle: int) -> None:
        with self._ctx():
            w = self._window(handle)
            try:
                w.SetActive()
                w.SetFocus()
            except Exception:
                pass

    def foreground_app(self) -> str:
        with self._ctx():
            try:
                return self._exe(self.auto.GetForegroundControl().ProcessId)
            except Exception:
                return ""

    def click(self, handle: int, ref: Any, double: bool = False, right: bool = False) -> None:
        with self._ctx():
            c = self._resolve(self._window(handle), ref)
            if not double and not right:
                try:
                    p = c.GetPattern(self.auto.PatternId.InvokePattern)
                    if p:
                        p.Invoke()
                        return
                except Exception:
                    pass
            (c.DoubleClick if double else c.RightClick if right else c.Click)(simulateMove=False)

    def type(self, handle: int, ref: Any, text: str, enter: bool) -> None:
        with self._ctx():
            win = self._window(handle)
            c = self._resolve(win, ref) if ref else self.auto.GetFocusedControl()
            if c is not None and getattr(c, "IsPassword", False):
                raise DesktopError("Star Desk never types into password fields")
            done = False
            if c is not None:
                try:
                    c.SetFocus()
                    vp = c.GetPattern(self.auto.PatternId.ValuePattern)
                    if vp and not vp.IsReadOnly and "\n" not in text:
                        vp.SetValue(text)
                        done = True
                except Exception:
                    done = False
            if not done:
                safe = "".join("{{}" if ch == "{" else "{}}" if ch == "}" else ch for ch in text)
                self.auto.SendKeys(safe, interval=0.01, waitTime=0.05)
            if enter:
                self.auto.SendKeys("{Enter}", waitTime=0.05)

    def keys(self, handle: int, combos: list[tuple[list[str], str]]) -> None:
        k = self.auto.Keys
        vk = {"CTRL": k.VK_CONTROL, "ALT": k.VK_MENU, "SHIFT": k.VK_SHIFT, "WIN": k.VK_LWIN, "ENTER": k.VK_RETURN,
              "TAB": k.VK_TAB, "ESC": k.VK_ESCAPE, "SPACE": k.VK_SPACE, "BACK": k.VK_BACK, "DELETE": k.VK_DELETE,
              "HOME": k.VK_HOME, "END": k.VK_END, "PGUP": k.VK_PRIOR, "PGDN": k.VK_NEXT, "UP": k.VK_UP,
              "DOWN": k.VK_DOWN, "LEFT": k.VK_LEFT, "RIGHT": k.VK_RIGHT, "INSERT": k.VK_INSERT,
              **{f"F{i}": getattr(k, f"VK_F{i}") for i in range(1, 13)}}
        with self._ctx():
            for mods, key in combos:
                code = vk.get(key) or (ord(key) if len(key) == 1 and key.isalnum() else None)
                if code is None:
                    self.auto.SendKeys(key, waitTime=0.05)
                    continue
                for m in mods:
                    self.auto.PressKey(vk[m], waitTime=0.02)
                self.auto.PressKey(code, waitTime=0.02)
                self.auto.ReleaseKey(code, waitTime=0.02)
                for m in reversed(mods):
                    self.auto.ReleaseKey(vk[m], waitTime=0.02)
                time.sleep(0.05)

    def launch(self, name: str) -> str:
        want = name.lower().removesuffix(".exe").strip()
        roots = [Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
                 Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs"]
        hits = []
        for r in roots:
            if r.is_dir():
                hits += [p for p in r.rglob("*.lnk") if want in p.stem.lower()]
        hits.sort(key=lambda p: (p.stem.lower() != want, len(p.stem)))
        if hits:
            os.startfile(str(hits[0]))  # type: ignore[attr-defined]
            return hits[0].stem
        import winreg

        try:
            winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                           rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{want}.exe").Close()
        except OSError:
            raise DesktopError(f"No app called '{name}' in the Start menu") from None
        os.startfile(f"{want}.exe")  # type: ignore[attr-defined]
        return want

    def focused(self, handle: int) -> str:
        with self._ctx():
            try:
                c = self.auto.GetFocusedControl()
                return f"{c.ControlTypeName.replace('Control', '')} \"{c.Name}\"" if c else ""
            except Exception:
                return ""

    def screenshot(self, handle: int, path: Path) -> None:
        with self._ctx():
            self._window(handle).CaptureToImage(str(path))


# ---------------------------------------------------------------------------
_backend: Any = None
_backend_lock = threading.Lock()
_snapshots: dict[int, list[Elem]] = {}


def backend() -> Any:
    global _backend
    with _backend_lock:
        if _backend is None:
            if IS_WINDOWS and os.environ.get("COWORK_DEMO_DESKTOP") != "1":
                try:
                    _backend = UIABackend()
                except Exception:
                    _backend = DemoBackend()
            else:
                _backend = DemoBackend()
        return _backend


def set_backend(b: Any) -> None:
    global _backend
    with _backend_lock:
        _backend = b
        _snapshots.clear()


def blocked_apps(settings: Any) -> set[str]:
    extra = {str(x).lower() for x in (settings.get("desktop.blocked_apps") or [])} if settings is not None else set()
    return FIXED_BLOCK | extra


def _on(settings: Any = None) -> bool:
    s = settings if settings is not None else online.SETTINGS
    return s is not None and bool(s.get("desktop.enabled", False))


def visible_windows(settings: Any) -> tuple[list[Win], int]:
    block = blocked_apps(settings)
    wins = backend().windows()
    ok = [w for w in wins if w.app.lower() not in block]
    return ok, len(wins) - len(ok)


def resolve_window(settings: Any, ref: str) -> Win:
    wins, _ = visible_windows(settings)
    r = str(ref).strip()
    if r.isdigit():
        for w in wins:
            if w.handle == int(r):
                return w
    low = r.lower()
    exact = [w for w in wins if w.title.lower() == low]
    part = exact or [w for w in wins if low and (low in w.title.lower() or low == w.app.lower())]
    if not part:
        raise DesktopError(f"No open window matches '{ref}' (desktop_list_windows shows them)")
    if len(part) > 1 and not exact:
        names = "; ".join(f"{w.handle}: {w.title}" for w in part[:6])
        raise DesktopError(f"Several windows match '{ref}': {names}. Use the number.")
    return part[0]


def _tier_for(ctx: ToolContext, window: str) -> tuple[int, str]:
    try:
        w = resolve_window(ctx.settings, window)
    except Exception:
        return 3, "app"
    trusted = {str(x).lower() for x in (ctx.settings.get("desktop.trusted_apps") or [])}
    return (2, "app") if w.app.lower() in trusted else (3, "app")


def _settle(b: Any, w: Win) -> str:
    time.sleep(SETTLE_S if b.name != "demo" else 0)
    _snapshots.pop(w.handle, None)  # the window changed: read it again before the next action
    title = next((x.title for x in b.windows() if x.handle == w.handle), w.title)
    f = b.focused(w.handle)
    return f"Window now: '{title}'" + (f"; focus on {f}" if f else "")


def _element(ctx: ToolContext, w: Win, element: int) -> Elem:
    snap = _snapshots.get(w.handle)
    if not snap:
        raise DesktopError("Read the window first (desktop_read_window) to get element numbers")
    el = next((e for e in snap if e.id == element), None)
    if el is None:
        raise DesktopError(f"There is no element [{element}] in the last reading of this window")
    try:
        backend().find(w.handle, el)
    except DesktopError:
        _snapshots.pop(w.handle, None)
        raise DesktopError("The window has changed; read it again (desktop_read_window)") from None
    return el


def _prepare(ctx: ToolContext, window: str) -> tuple[Any, Win]:
    if not _on(ctx.settings):
        raise DesktopError("Desktop control is off (Settings → Desktop apps)")
    w = resolve_window(ctx.settings, window)
    b = backend()
    b.activate(w.handle)
    fg = b.foreground_app()
    if fg and fg.lower() in blocked_apps(ctx.settings):
        raise DesktopError("A protected window is in front (security prompt, terminal or password manager); "
                           "Star Desk will not act on it")
    return b, w


def _run(fn):
    import functools

    @functools.wraps(fn)
    def wrapper(ctx: ToolContext, a: Any) -> ToolResult:
        try:
            return fn(ctx, a)
        except DesktopError as e:
            return ToolResult(False, str(e))
    return wrapper


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------
class NoArgs(BaseModel):
    pass


class ReadArgs(BaseModel):
    window: str = Field(..., description="Window number or part of its title")
    find: Optional[str] = Field(None, max_length=100, description="Only elements containing this text")


class ClickArgs(BaseModel):
    window: str = Field(..., description="Window number or part of its title")
    element: int = Field(..., ge=1, description="Element number from desktop_read_window")
    double: bool = False
    right: bool = False


class TypeArgs(BaseModel):
    window: str = Field(..., description="Window number or part of its title")
    text: str = Field(..., max_length=5000)
    element: Optional[int] = Field(None, ge=1, description="Element number; default the focused one")
    enter: bool = Field(False, description="Press Enter afterwards")


class KeysArgs(BaseModel):
    window: str = Field(..., description="Window number or part of its title")
    keys: str = Field(..., max_length=200, description="e.g. 'Ctrl+S' or 'Alt+F, Down, Enter'")


class OpenArgs(BaseModel):
    name: str = Field(..., min_length=2, max_length=80, description="App name as in the Start menu, e.g. Notepad")


@tool("desktop_list_windows", tier=1, risk="read", group="desktop", available=_on,
      summarize=lambda a: "List open windows")
@_run
def desktop_list_windows(ctx: ToolContext, a: NoArgs) -> ToolResult:
    """List open app windows (number, title, program)."""
    if not _on(ctx.settings):
        return ToolResult(False, "Desktop control is off (Settings → Desktop apps)")
    wins, hidden = visible_windows(ctx.settings)
    lines = [f"{w.handle}: {w.title} ({w.app or 'app'})" for w in wins]
    msg = f"{len(wins)} window(s)" + (f"; {hidden} protected window(s) hidden" if hidden else "")
    return ToolResult(True, msg, data={"windows": lines, "hidden": hidden},
                      preview={"kind": "text", "text": "\n".join(lines) or "No windows"})


@tool("desktop_read_window", tier=1, risk="read", group="desktop", available=_on,
      summarize=lambda a: f"Read window '{getattr(a, 'window', '')}'")
@_run
def desktop_read_window(ctx: ToolContext, a: ReadArgs) -> ToolResult:
    """Read a window as numbered elements (buttons, fields, menus, lists) to act on with click/type."""
    if not _on(ctx.settings):
        return ToolResult(False, "Desktop control is off (Settings → Desktop apps)")
    w = resolve_window(ctx.settings, a.window)
    elems = backend().read(w.handle, MAX_ELEMENTS)
    _snapshots[w.handle] = elems
    shown = [e for e in elems if not a.find or a.find.lower() in (e.name + " " + str(e.value or "")).lower()]
    text = "\n".join(e.line() for e in shown)
    from core.online import frame

    return ToolResult(True, f"Read '{w.title}': {len(elems)} element(s)" + (" (cut)" if len(elems) >= MAX_ELEMENTS else ""),
                      data={"window": w.handle, "content": frame(w.app or "a desktop app", text, 9000)},
                      preview={"kind": "text", "text": text or "(empty)"})


@tool("desktop_click", tier=3, risk="app", group="desktop", available=_on,
      classify=lambda ctx, a: _tier_for(ctx, a.window),
      summarize=lambda a: f"Click element [{getattr(a, 'element', '?')}] in '{getattr(a, 'window', '')}'")
@_run
def desktop_click(ctx: ToolContext, a: ClickArgs) -> ToolResult:
    """Click an element (number from desktop_read_window). Cannot be undone."""
    b, w = _prepare(ctx, a.window)
    el = _element(ctx, w, a.element)
    b.click(w.handle, el.ref, a.double, a.right)
    label = f'{el.type} "{el.name}"' if el.name else el.type
    return ToolResult(True, f"{'Double-clicked' if a.double else 'Right-clicked' if a.right else 'Clicked'} {label}. "
                      + _settle(b, w))


@tool("desktop_type", tier=3, risk="app", group="desktop", available=_on,
      classify=lambda ctx, a: _tier_for(ctx, a.window),
      summarize=lambda a: f"Type '{getattr(a, 'text', '')[:30]}' in '{getattr(a, 'window', '')}'")
@_run
def desktop_type(ctx: ToolContext, a: TypeArgs) -> ToolResult:
    """Type text into a field (element number) or the focused field. Never into password fields."""
    b, w = _prepare(ctx, a.window)
    el = _element(ctx, w, a.element) if a.element else None
    if el is not None and el.password:
        return ToolResult(False, "Star Desk never types into password fields")
    b.type(w.handle, el.ref if el else None, a.text, a.enter)
    where = f'into {el.type} "{el.name}"' if el else "into the focused field"
    return ToolResult(True, f"Typed {len(a.text)} character(s) {where}" + (" and pressed Enter" if a.enter else "")
                      + ". " + _settle(b, w))


@tool("desktop_keys", tier=3, risk="app", group="desktop", available=_on,
      classify=lambda ctx, a: _tier_for(ctx, a.window),
      summarize=lambda a: f"Press {getattr(a, 'keys', '')} in '{getattr(a, 'window', '')}'")
@_run
def desktop_keys(ctx: ToolContext, a: KeysArgs) -> ToolResult:
    """Press keys or shortcuts in a window, e.g. 'Ctrl+S', 'Alt+F, Down, Enter'."""
    combos = parse_keys(a.keys)
    b, w = _prepare(ctx, a.window)
    b.keys(w.handle, combos)
    return ToolResult(True, f"Pressed {a.keys}. " + _settle(b, w))


@tool("desktop_open_app", tier=3, risk="app", group="desktop", available=_on,
      summarize=lambda a: f"Open {getattr(a, 'name', 'an app')}")
@_run
def desktop_open_app(ctx: ToolContext, a: OpenArgs) -> ToolResult:
    """Start an app by its Start-menu name (e.g. Notepad, Tally, Calculator)."""
    if not _on(ctx.settings):
        return ToolResult(False, "Desktop control is off (Settings → Desktop apps)")
    want = a.name.lower().strip()
    if (want if want.endswith(".exe") else want + ".exe") in blocked_apps(ctx.settings) or \
            any(want in x.removesuffix(".exe") for x in ("cmd", "powershell", "pwsh", "regedit", "terminal")):
        return ToolResult(False, f"{a.name} is a protected program; Star Desk will not open it")
    b = backend()
    before = {w.handle for w in b.windows()}
    started = b.launch(a.name)
    time.sleep(1.5 if b.name != "demo" else 0)
    new = [w for w in visible_windows(ctx.settings)[0] if w.handle not in before]
    msg = f"Started {started}" + (f"; new window: {new[0].handle}: {new[0].title}" if new else "")
    return ToolResult(True, msg, data={"windows": [f"{w.handle}: {w.title}" for w in new]})


@tool("desktop_screenshot", tier=1, risk="read", group="desktop", available=_on,
      summarize=lambda a: f"Screenshot of '{getattr(a, 'window', '')}'")
@_run
def desktop_screenshot(ctx: ToolContext, a: ReadArgs) -> ToolResult:
    """Show the user a picture of a window (for checking the result)."""
    if not _on(ctx.settings):
        return ToolResult(False, "Desktop control is off (Settings → Desktop apps)")
    w = resolve_window(ctx.settings, a.window)
    folder = data_dir() / "desktop-shots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{w.handle}-{int(time.time() * 1000)}.png"
    backend().screenshot(w.handle, path)
    from tools.preview import image_data_url

    return ToolResult(True, f"Screenshot of '{w.title}' shown to the user",
                      data={"note": "The picture is shown to the user; read the window for its text."},
                      preview={"kind": "image", "data_url": image_data_url(path), "path": str(path)})


__all__ = ["Win", "Elem", "DemoBackend", "backend", "set_backend", "parse_keys"]
