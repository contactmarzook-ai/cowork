"""Lazy imports for heavy libraries (SPEC §41.4).

``pd = lazy_module("pandas")`` gives a stand-in module that imports pandas on first attribute use, so the
backend starts without paying for pandas, numpy and openpyxl until a tool actually needs them. Works the same
frozen (PyInstaller) and from source, unlike ``importlib.util.LazyLoader``.
"""
from __future__ import annotations

import importlib
import sys
import types


class _LazyModule(types.ModuleType):
    def __init__(self, name: str):
        super().__init__(name)
        self.__dict__["_lazy_name"] = name

    def _load(self) -> types.ModuleType:
        mod = importlib.import_module(self.__dict__["_lazy_name"])
        self.__dict__.update(mod.__dict__)
        return mod

    def __getattr__(self, attr: str):
        return getattr(self._load(), attr)

    def __dir__(self):
        return dir(self._load())


def lazy_module(name: str) -> types.ModuleType:
    """The real module if it is already imported, otherwise a stand-in that imports it when first used."""
    return sys.modules.get(name) or _LazyModule(name)
