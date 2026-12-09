"""ask_online_for_code (SPEC §38.2): better Python from a stronger online model, through its official API.

The local model is good at chatting but its analysis code is sometimes wrong. With ``code_runner.online_help`` on
(``ask`` or ``auto``) Star Desk turns the request into a self-contained coding prompt that holds the goal, the sandbox
rules and a *profile* of each input file (columns, types, row counts; sample rows only when allowed). It sends this
to the online model (OpenAI / Anthropic / OpenRouter key), takes the Python it returns and runs it here in the normal
sandbox. The data never leaves the PC; the prompt passes the privacy guard. No browser automation of chat websites.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from core import online
from security import pii_guard as pii
from tools.base import ToolContext, ToolResult, tool
from tools.code_runner import RunPythonArgs, run_python

SAMPLE_ROWS = 3
SAMPLE_CHARS = 40
MAX_PROMPT = 12000
SYSTEM = (
    "You write one Python 3 script for a locked-down sandbox on the user's PC.\n"
    "Rules: pandas as pd, numpy as np and matplotlib.pyplot as plt are already imported (Agg backend). "
    "INPUTS is a list of the input file paths in the order given. Write every output file (xlsx, csv, png, ...) "
    "into the current folder (OUTPUT_DIR). There is no network and you cannot install packages; openpyxl is "
    "available. print() the key results in a few short lines. Handle messy data (strip column names, coerce "
    "numbers with pd.to_numeric(errors='coerce'), parse dates with errors='coerce').\n"
    "Reply with exactly one ```python code block and nothing else.")


class AskCodeArgs(BaseModel):
    goal: str = Field(..., min_length=3, max_length=3000, description="What the code must do, in the user's words")
    inputs: list[str] = Field(default_factory=list, description="Files the code reads")
    previous_code: Optional[str] = Field(None, max_length=20000, description="Code that did not work, if any")
    problem: Optional[str] = Field(None, max_length=2000, description="What was wrong with it")
    output_folder: Optional[str] = Field(None, description="Default: a new 'Python output' folder")


def mode(settings: Any) -> str:
    m = settings.get("code_runner.online_help", "off") if settings is not None else "off"
    return m if m in ("ask", "auto") else "off"


def _blocked_reason(settings: Any) -> str | None:
    if settings is None or mode(settings) == "off":
        return "Online help for code is off (Settings → Code runner)"
    if not settings.get("code_runner.enabled", True):
        return "The code runner is turned off in Settings → Code runner"
    if settings.policy.values.get("llm.mode") == "local":
        return "Your organisation does not allow online models on this PC"
    provider = settings.get("llm.cloud.provider")
    if not provider or not settings.api_key(provider):
        return "Add an API key for the online model first (Settings → AI model → Online API)"
    return None


def _available() -> bool:
    return _blocked_reason(online.SETTINGS) is None


def _tier(ctx: ToolContext, a: AskCodeArgs) -> tuple[int, str]:
    return (3, "send") if mode(ctx.settings) == "ask" else (2, "create")


def _cut(v: Any) -> Any:
    s = str(v)
    return s if len(s) <= SAMPLE_CHARS else s[:SAMPLE_CHARS - 1] + "…"


def profile(path: Path, samples: bool) -> str:
    """A short description of one input file: never its contents, apart from optional cut sample rows."""
    import pandas as pd

    size = path.stat().st_size if path.exists() else 0
    head = f"- {path.name} ({path.suffix.lower().lstrip('.') or 'file'}, {size // 1024} KB)"
    ext = path.suffix.lower()
    try:
        if ext in (".csv", ".tsv"):
            sep = "\t" if ext == ".tsv" else None
            df = pd.read_csv(path, sep=sep, engine="python", nrows=2000)
            with path.open("rb") as f:
                rows = max(0, sum(1 for _ in f) - 1)
            return head + "\n" + _frame_profile(df, rows, samples)
        if ext in (".xlsx", ".xlsm", ".xls"):
            sheets = pd.read_excel(path, sheet_name=None, nrows=2000)
            parts = [head]
            for name, df in list(sheets.items())[:8]:
                parts.append(f"  sheet '{name}':\n" + _frame_profile(df, _sheet_rows(path, name, len(df)), samples,
                                                                       indent="    "))
            return "\n".join(parts)
    except Exception as e:  # unreadable: name and size only
        return head + f" (could not be profiled: {e.__class__.__name__})"
    return head


def _sheet_rows(path: Path, sheet: str, fallback: int) -> int:
    try:
        from openpyxl import load_workbook

        wb = load_workbook(path, read_only=True)
        n = max(0, (wb[sheet].max_row or 1) - 1)
        wb.close()
        return n
    except Exception:
        return fallback


def _frame_profile(df, rows: int, samples: bool, indent: str = "  ") -> str:
    cols = ", ".join(f"{str(c).strip()} ({df[c].dtype})" for c in df.columns[:60])
    out = f"{indent}{rows} rows; columns: {cols}" + (" …" if len(df.columns) > 60 else "")
    if samples and len(df):
        sample = df.head(SAMPLE_ROWS).astype(object).where(df.head(SAMPLE_ROWS).notna(), "")
        lines = [" | ".join(_cut(v) for v in r) for r in sample.values.tolist()]
        out += f"\n{indent}sample rows:\n" + "\n".join(indent + "  " + ln for ln in lines)
    return out


def build_prompt(settings: Any, a: AskCodeArgs, inputs: list[Path]) -> tuple[str, int]:
    """(masked user prompt, number of values masked)."""
    samples = bool(settings.get("code_runner.share_samples", False))
    parts = [f"Task: {a.goal.strip()}"]
    if inputs:
        parts.append("Input files (INPUTS, in this order):\n" + "\n".join(profile(p, samples) for p in inputs))
    else:
        parts.append("There are no input files.")
    if a.previous_code:
        parts.append("An earlier attempt:\n```python\n" + a.previous_code.strip()[:8000] + "\n```")
    if a.problem:
        parts.append("What was wrong with it: " + a.problem.strip())
    text = "\n\n".join(parts)[:MAX_PROMPT]
    res = pii.mask(text, pii.Vault(), contacts=True)
    masked = re.sub(r"\[([A-Z_]+)_\d+\]", r"[\1]", res.text)  # tags only: nothing to unmask later
    return masked, len(res.findings)


def extract_code(reply: str) -> str | None:
    m = re.search(r"```(?:python|py)?[ \t]*\n(.*?)```", reply or "", re.S | re.I)
    if m:
        return m.group(1).strip() or None
    txt = (reply or "").strip()
    return txt if txt and ("import " in txt or "print(" in txt or "pd." in txt) else None


def _model_name(settings: Any) -> str:
    provider = settings.get("llm.cloud.provider")
    return settings.get("code_runner.online_model") or settings.get(f"llm.cloud.models.{provider}") or provider


def _describe(ctx: ToolContext, a: AskCodeArgs) -> dict:
    try:
        inputs = [ctx.path(p, must_exist=True) for p in a.inputs]
        prompt, n = build_prompt(ctx.settings, a, inputs)
    except Exception as e:
        return {"preview": {"kind": "text", "text": f"(prompt not ready: {e})"}}
    provider = ctx.settings.get("llm.cloud.provider")
    note = (f"This prompt goes to {provider} ({_model_name(ctx.settings)}). Your files stay on this PC; only "
            f"their column names and types are described" + (f"; {n} sensitive value(s) masked" if n else "") + ".")
    return {"preview": {"kind": "code", "language": "markdown", "code": SYSTEM + "\n\n" + prompt, "stdout": note}}


@tool("ask_online_for_code", tier=3, risk="send", group="code", classify=_tier, describe=_describe,
      available=_available, summarize=lambda a: "Ask the online model for Python code and run it")
def ask_online_for_code(ctx: ToolContext, a: AskCodeArgs) -> ToolResult:
    """When run_python failed or its result is not what the user wanted: get better Python from the online model
    (only column names/types are sent, never the data) and run it here in the sandbox."""
    reason = _blocked_reason(ctx.settings)
    if reason:
        return ToolResult(False, reason)
    factory = ctx.extras.get("cloud_llm")
    if factory is None:
        return ToolResult(False, "The online model is not available for this run")
    inputs = [ctx.path(p, must_exist=True) for p in a.inputs]
    prompt, masked = build_prompt(ctx.settings, a, inputs)
    ctx.progress(f"Asking {_model_name(ctx.settings)} for the code…")
    from langchain_core.messages import HumanMessage, SystemMessage

    try:
        reply = factory(ctx.settings.get("code_runner.online_model") or None).invoke(
            [SystemMessage(content=SYSTEM), HumanMessage(content=prompt)])
    except Exception as e:
        return ToolResult(False, f"The online model did not answer: {e.__class__.__name__}: {str(e)[:200]}")
    text = reply.content if isinstance(reply.content, str) else "".join(
        p.get("text", "") if isinstance(p, dict) else str(p) for p in reply.content or [])
    code = extract_code(text)
    if not code:
        return ToolResult(False, "The online model did not return Python code")
    ctx.check_cancel()
    res = run_python(ctx, RunPythonArgs(code=code, inputs=a.inputs, output_folder=a.output_folder))
    data = dict(res.data or {}) if isinstance(res.data, dict) else {}
    data.update({"code": code, "model": _model_name(ctx.settings), "prompt_chars": len(prompt), "masked": masked})
    summary = f"Code from {_model_name(ctx.settings)}: " + res.summary[0].lower() + res.summary[1:]
    summary = summary.replace(": ran python", ": ran Python").replace(": the python", ": the Python")
    preview = res.preview or {"kind": "code", "language": "python", "code": code, "stdout": data.get("stdout", "")}
    preview["source"] = "online"
    return ToolResult(res.ok, summary, data=data, preview=preview, outputs=res.outputs, op_id=res.op_id)
