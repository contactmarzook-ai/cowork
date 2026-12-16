"""Tool framework: specs, context, results, registry, tier classification (SPEC §6)."""
from __future__ import annotations

import json
import logging
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from core.errors import CoworkError, SandboxViolation
from core.settings import Settings
from security.backup import BackupService, Operation
from security.sandbox import Sandbox

log = logging.getLogger(__name__)

MODEL_RESULT_CHARS = 6000  # cloud models (and the default)
# Local mode (SPEC §41.4): a tool result costs prompt-processing time on every later turn of a CPU-only 8 GB
# laptop, so the model gets about 1,800 tokens of it. Tool results are JSON with numbers, about 3 characters a
# token. The full data still reaches the Right Pane preview and Python tools; only the model's copy is cut.
LOCAL_RESULT_TOKENS = 1800
CHARS_PER_TOKEN = 3
LOCAL_RESULT_CHARS = LOCAL_RESULT_TOKENS * CHARS_PER_TOKEN


@dataclass
class ToolResult:
    ok: bool
    summary: str
    data: Any = None
    preview: dict | None = None
    op_id: str | None = None
    outputs: list[str] = field(default_factory=list)

    def for_model(self, limit: int = MODEL_RESULT_CHARS) -> str:
        payload = {"ok": self.ok, "summary": self.summary}
        if self.data is not None:
            payload["data"] = self.data
        if self.outputs:
            payload["outputs"] = self.outputs
        s = json.dumps(payload, default=str, ensure_ascii=False)
        if len(s) > limit:
            s = s[:limit] + ' …[truncated — ask for a narrower range/page if you need more]'
        return s

    def to_event(self) -> dict:
        return {"ok": self.ok, "summary": self.summary, "preview": self.preview, "op_id": self.op_id,
                "outputs": self.outputs}


@dataclass
class ToolContext:
    sandbox: Sandbox
    backup: BackupService
    settings: Settings
    run_id: str | None = None
    thread_id: str | None = None
    call_id: str | None = None
    progress_cb: Callable[[str, float | None], None] | None = None
    cancel: threading.Event | None = None
    extras: dict[str, Any] = field(default_factory=dict)

    def progress(self, message: str, pct: float | None = None) -> None:
        if self.progress_cb:
            try:
                self.progress_cb(message, pct)
            except Exception:
                pass

    def check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise InterruptedError("Cancelled by user")

    def begin_op(self, tool: str, tier: int, args: dict | None = None) -> Operation:
        return self.backup.begin(tool, tier, run_id=self.run_id, thread_id=self.thread_id, args=args)

    def path(self, p: str, **kw) -> Path:
        return self.sandbox.resolve(p, **kw)


@dataclass
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    func: Callable[[ToolContext, Any], ToolResult]
    tier: int
    risk: str
    group: str
    classify: Callable[[ToolContext, Any], tuple[int, str]] | None = None
    describe: Callable[[ToolContext, Any], dict] | None = None
    summarize: Callable[[Any], str] | None = None
    editable_fields: list[str] = field(default_factory=list)
    available: Callable[[], bool] = lambda: True

    def schema(self) -> dict:
        if self._schema is None:
            params = self.args_model.model_json_schema()
            self._schema = {"type": "function", "function": {"name": self.name, "description": self.description,
                                                             "parameters": compact_schema(params)}}
        return self._schema

    _schema: dict | None = field(default=None, repr=False, compare=False)


def compact_schema(obj: Any) -> Any:
    """Shrink a Pydantic JSON schema for small-context local models (fewer tokens, same meaning):
    drop titles and null defaults, and turn ``anyOf: [X, null]`` (Optional[X]) into plain ``X``."""
    if isinstance(obj, list):
        return [compact_schema(v) for v in obj]
    if not isinstance(obj, dict):
        return obj
    obj = dict(obj)
    obj.pop("title", None)
    if "default" in obj and obj["default"] is None:
        obj.pop("default")
    any_of = obj.get("anyOf")
    if isinstance(any_of, list):
        non_null = [x for x in any_of if not (isinstance(x, dict) and x.get("type") == "null")]
        if len(non_null) == 1 and len(non_null) < len(any_of):
            obj.pop("anyOf")
            merged = {**non_null[0], **obj}
            obj = merged
    return {k: compact_schema(v) for k, v in obj.items()}


REGISTRY: dict[str, ToolSpec] = {}


def tool(name: str, *, tier: int, risk: str, group: str, classify=None, describe=None, summarize=None,
         editable_fields: list[str] | None = None, available: Callable[[], bool] | None = None):
    """Register a tool. The function signature is ``fn(ctx, args: ArgsModel) -> ToolResult``;
    its docstring is the description shown to the model."""

    def deco(fn):
        import inspect
        import typing

        hints = typing.get_type_hints(fn)
        params = list(inspect.signature(fn).parameters)
        model = hints[params[1]]
        REGISTRY[name] = ToolSpec(name=name, description=inspect.cleandoc(fn.__doc__ or name), args_model=model,
                                  func=fn, tier=tier, risk=risk, group=group, classify=classify,
                                  describe=describe, summarize=summarize, editable_fields=editable_fields or [],
                                  available=available or (lambda: True))
        return fn

    return deco


# ---------------------------------------------------------------------------
# classification & execution
# ---------------------------------------------------------------------------
RISK_LABEL = {"read": "read", "create": "create", "edit": "edit", "move": "move", "delete": "delete",
              "overwrite": "overwrite", "send": "send"}


@dataclass
class Classified:
    call_id: str
    name: str
    args: dict
    tier: int
    risk: str
    error: str | None = None

    def to_dict(self) -> dict:
        return {"id": self.call_id, "name": self.name, "args": self.args, "tier": self.tier, "risk": self.risk,
                "error": self.error}


def parse_args(spec: ToolSpec, args: dict) -> BaseModel:
    return spec.args_model.model_validate(args or {})


def classify_call(ctx: ToolContext, call_id: str, name: str, args: dict) -> Classified:
    spec = REGISTRY.get(name)
    if spec is None:
        return Classified(call_id, name, args, 1, "read", f"Unknown tool '{name}'")
    try:
        parsed = parse_args(spec, args)
    except ValidationError as e:
        return Classified(call_id, name, args, 1, "read", _validation_msg(e))
    tier, risk = spec.tier, spec.risk
    if spec.classify:
        try:
            tier, risk = spec.classify(ctx, parsed)
        except SandboxViolation as e:
            return Classified(call_id, name, args, 1, "read", e.message + f": {e.path}")
        except Exception as e:  # classification must never crash the run
            log.warning("classify %s failed: %s", name, e)
    return Classified(call_id, name, args, tier, risk)


def _validation_msg(e: ValidationError) -> str:
    parts = []
    for err in e.errors()[:5]:
        loc = ".".join(str(x) for x in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('msg')}")
    return "Invalid arguments — " + "; ".join(parts)


def summarize_call(name: str, args: dict) -> str:
    spec = REGISTRY.get(name)
    if spec and spec.summarize:
        try:
            return spec.summarize(parse_args(spec, args))
        except Exception:
            pass
    short = []
    for k, v in (args or {}).items():
        sv = v if isinstance(v, (int, float, bool)) else str(v)
        if isinstance(sv, str):
            sv = Path(sv).name if ("path" in k or k in ("src", "dest", "root")) and sv else sv
            sv = sv if len(sv) <= 40 else sv[:37] + "…"
        short.append(f"{k}={sv}")
        if len(short) >= 3:
            break
    return f"{name.replace('_', ' ')} ({', '.join(short)})" if short else name.replace("_", " ")


def describe_call(ctx: ToolContext, c: Classified) -> dict:
    spec = REGISTRY[c.name]
    base = {"call_id": c.call_id, "tool": c.name, "tier": c.tier, "risk": c.risk,
            "title": summarize_call(c.name, c.args), "details": c.args, "preview": None,
            "editable_fields": spec.editable_fields}
    if spec.describe:
        try:
            base.update(spec.describe(ctx, parse_args(spec, c.args)) or {})
        except Exception as e:
            log.warning("describe %s failed: %s", c.name, e)
    return base


# groups the user switched off for one message (SPEC §39.1)
_VISUAL_OFF = ("Visual mode is off for this message. Do the task with the background tools (files, Excel, Word, "
               "Outlook), or ask the user to turn on Visual in the chat box.")
BLOCKED_MESSAGES = {"web": "Web search is off for this message. Answer from the files and your own knowledge, "
                           "or ask the user to turn on 🌐 Web in the chat box.",
                    "visual_web": _VISUAL_OFF, "visual_desktop": _VISUAL_OFF}


def execute_call(ctx: ToolContext, name: str, args: dict) -> ToolResult:
    spec = REGISTRY.get(name)
    if spec is None:
        return ToolResult(False, f"Unknown tool '{name}'. Use only the tools provided.")
    if spec.group in ((ctx.extras or {}).get("blocked_groups") or ()):
        return ToolResult(False, BLOCKED_MESSAGES.get(spec.group, f"Tool '{name}' is turned off for this message."))
    if not spec.available():
        return ToolResult(False, f"Tool '{name}' is not available on this computer.")
    try:
        parsed = parse_args(spec, args)
    except ValidationError as e:
        return ToolResult(False, _validation_msg(e))
    try:
        return spec.func(ctx, parsed)
    except SandboxViolation as e:
        return ToolResult(False, f"Blocked: {e.message}: {e.path}")
    except InterruptedError as e:
        return ToolResult(False, str(e) or "Cancelled")
    except CoworkError as e:
        return ToolResult(False, e.message)
    except FileNotFoundError as e:
        return ToolResult(False, f"File not found: {e.filename or e}")
    except PermissionError as e:
        return ToolResult(False, f"Permission denied (is the file open in another program?): {e.filename or e}")
    except Exception as e:
        log.error("tool %s crashed: %s\n%s", name, e, traceback.format_exc())
        return ToolResult(False, f"{name} failed: {e.__class__.__name__}: {e}")


def available_specs(groups: set[str] | None = None) -> list[ToolSpec]:
    return [s for s in REGISTRY.values() if s.available() and (groups is None or s.group in groups)]


def load_all_tools() -> dict[str, ToolSpec]:
    # importing registers the tools
    from tools import (audio, batch, code_assist, code_runner, connectors, desktop, diff_docs, excel,  # noqa: F401
                       excel_rich, files, helpers, office_live, outlook, pdf_ocr, ppt, project_memory,
                       visual_desktop, visual_web,
                       web, word, word_review)

    return REGISTRY
