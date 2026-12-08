"""Workspace sandbox guard (SPEC §9.1).

Every path a tool touches goes through :meth:`Sandbox.resolve`. Anything that does not land
inside an approved workspace root after resolving ``..``, symlinks and junctions is rejected.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable, Iterable

from core.errors import SandboxViolation

HISTORY_DIRNAME = ".cowork_history"
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_ENV_ALLOWED = re.compile(r"%(OneDrive\w*|USERPROFILE)%", re.IGNORECASE)


def _norm(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _is_within(child: str, root: str) -> bool:
    if child == root:
        return True
    root_sep = root if root.endswith(os.sep) else root + os.sep
    return child.startswith(root_sep)


class Sandbox:
    def __init__(self, roots: Callable[[], Iterable[str]] | Iterable[str], read_only_roots: Iterable[str] = ()):
        """``read_only_roots``: app folders tools may read but never write (pasted screenshots, SPEC §20.4)."""
        self._roots_src = roots
        self.read_only_roots = [Path(r).expanduser().resolve(strict=False) for r in read_only_roots]

    # ---- roots ---------------------------------------------------------
    def roots(self) -> list[Path]:
        src = self._roots_src() if callable(self._roots_src) else self._roots_src
        out = []
        for r in src:
            try:
                out.append(Path(r).expanduser().resolve(strict=False))
            except (OSError, RuntimeError):
                continue
        return out

    def default_root(self) -> Path:
        roots = self.roots()
        if not roots:
            raise SandboxViolation("", "No approved workspace folders. Add one in Settings → Workspaces.")
        return roots[0]

    # ---- validation ----------------------------------------------------
    @staticmethod
    def _precheck(raw: str) -> None:
        if not raw or not raw.strip():
            raise SandboxViolation(raw, "Empty path")
        if "\x00" in raw:
            raise SandboxViolation(raw, "Invalid character in path")
        if raw.startswith(("\\\\?\\", "\\\\.\\", "//?/", "//./")):
            raise SandboxViolation(raw, "Device paths are not allowed")
        # NTFS alternate data streams: a ':' anywhere except the drive letter position.
        body = raw[2:] if re.match(r"^[A-Za-z]:", raw) else raw
        if ":" in body:
            raise SandboxViolation(raw, "Alternate data streams / ':' are not allowed in paths")
        for part in re.split(r"[\\/]", raw):
            stem = part.split(".")[0].upper().strip()
            if stem in _RESERVED:
                raise SandboxViolation(raw, f"Reserved device name '{part}'")

    def _expand(self, raw: str) -> str:
        def repl(m: re.Match) -> str:
            return os.environ.get(m.group(1), m.group(0))

        s = _ENV_ALLOWED.sub(repl, raw)
        if s.startswith("~"):
            s = os.path.expanduser(s)
        return s

    def resolve(self, path: str | os.PathLike, *, must_exist: bool = False, for_write: bool = False,
                allow_history: bool = False) -> Path:
        raw = os.fspath(path)
        self._precheck(raw)
        expanded = self._expand(raw)
        p = Path(expanded)
        if not p.is_absolute():
            p = self.default_root() / p
        try:
            resolved = p.resolve(strict=False)
        except (OSError, RuntimeError) as e:
            raise SandboxViolation(raw, f"Cannot resolve path: {e}") from e

        roots = self.roots()
        n = _norm(resolved)
        if not any(_is_within(n, _norm(r)) for r in roots):
            if for_write or not any(_is_within(n, _norm(r)) for r in self.read_only_roots):
                raise SandboxViolation(raw)
        parts_lower = [x.lower() for x in resolved.parts]
        if HISTORY_DIRNAME in parts_lower and not allow_history:
            raise SandboxViolation(raw, "The .cowork_history folder is managed by the app")
        if must_exist and not resolved.exists():
            raise SandboxViolation(raw, f"File not found: {resolved}")
        if for_write and resolved.exists() and resolved.is_dir() and resolved in roots:
            # writing *over* a root directory itself is never allowed
            raise SandboxViolation(raw, "Cannot overwrite a workspace root")
        return resolved

    def is_read_only(self, path: str | os.PathLike) -> bool:
        """True for paths that are only reachable through a read-only root (e.g. pasted screenshots)."""
        n = _norm(Path(path).resolve(strict=False))
        return not any(_is_within(n, _norm(r)) for r in self.roots()) and \
            any(_is_within(n, _norm(r)) for r in self.read_only_roots)

    def is_allowed(self, path: str | os.PathLike) -> bool:
        try:
            self.resolve(path)
            return True
        except SandboxViolation:
            return False

    def workspace_for(self, resolved: Path) -> Path:
        n = _norm(resolved)
        best: Path | None = None
        for r in self.roots():
            if _is_within(n, _norm(r)) and (best is None or len(str(r)) > len(str(best))):
                best = r
        if best is None:
            raise SandboxViolation(str(resolved))
        return best
