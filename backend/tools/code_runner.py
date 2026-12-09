"""run_python: sandboxed one-off analysis and charts (SPEC §32.1).

The model's code runs in a separate, locked-down process: the frozen backend in ``--run-script`` mode, with
pandas, numpy, openpyxl and matplotlib. It may read only the approved folders and write only into its output
folder. It has no network and runs within CPU, memory and time limits. The files it writes are deliverables,
and Undo removes them.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from core.paths import data_dir
from security import isolation
from security.backup import fingerprint
from tools.base import ToolContext, ToolResult, tool

DEFAULTS = {"enabled": True, "timeout_seconds": 120, "memory_mb": 2048}
MAX_EXISTING_FILES = 50
MAX_EXISTING_BYTES = 100 * 1024 * 1024


class RunPythonArgs(BaseModel):
    code: str = Field(..., description="Python 3. pd, np, plt ready; INPUTS = input paths; save files in OUTPUT_DIR "
                                       "(the current folder); print() results")
    inputs: list[str] = Field(default_factory=list, description="Files the code reads")
    output_folder: Optional[str] = Field(None, description="Default: a new 'Python output' folder")


def limits(ctx_settings) -> dict:
    cfg = {**DEFAULTS, **(ctx_settings.get("code_runner", {}) or {})}
    cfg["timeout_seconds"] = max(5, min(1800, int(cfg["timeout_seconds"])))
    cfg["memory_mb"] = max(256, min(16384, int(cfg["memory_mb"])))
    return cfg


def _tier(ctx: ToolContext, a: RunPythonArgs) -> tuple[int, str]:
    if not a.output_folder:
        return 2, "create"
    p = ctx.path(a.output_folder)
    if p.exists() and (not p.is_dir() or any(p.iterdir())):
        return 3, "overwrite"
    return 2, "create"


def _default_folder(ctx: ToolContext, inputs: list[Path]) -> Path:
    base = inputs[0].parent if inputs else (ctx.sandbox.roots() or [None])[0]
    if base is None:
        raise ValueError("Approve a workspace folder first")
    stamp = datetime.now().strftime("%Y-%m-%d %H%M%S")
    p = base / f"Python output {stamp}"
    n = 2
    while p.exists():
        p = base / f"Python output {stamp} ({n})"
        n += 1
    return p


def runner_command(job_file: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-script", str(job_file)]
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    return [sys.executable, str(main_py), "--run-script", str(job_file)]


def execute(code: str, inputs: list[str], out_dir: Path, read_roots: list[str], cfg: dict,
            cancel=None) -> dict:
    """Run code in the isolated child; returns the child's result dict plus ``timed_out``/``isolation``."""
    job_root = data_dir() / "code-runs"
    job_root.mkdir(parents=True, exist_ok=True)
    job_dir = Path(tempfile.mkdtemp(prefix="run-", dir=job_root))
    (job_dir / "mpl").mkdir()
    # Low integrity only for a new/empty output folder: labelling the user's existing files is not wanted
    low = isolation.IS_WIN and not any(out_dir.iterdir()) and isolation.label_low(job_dir) and \
        isolation.label_low(out_dir)
    # a venv's python.exe on Windows is a launcher with a child process: allow it in development only
    one_process = getattr(sys, "frozen", False) or sys.prefix == sys.base_prefix
    job = isolation.create_job(memory_mb=cfg["memory_mb"], cpu_seconds=cfg["timeout_seconds"],
                               one_process=one_process)
    payload = {"code": code, "inputs": inputs, "output_dir": str(out_dir), "read_roots": read_roots,
               "memory_mb": cfg["memory_mb"], "cpu_seconds": cfg["timeout_seconds"], "low_integrity": low,
               "job_object": job is not None}
    job_file = job_dir / "job.json"
    job_file.write_text(json.dumps(payload), "utf-8")
    flags = (isolation.CREATE_NO_WINDOW | (isolation.CREATE_SUSPENDED if job else 0)) if isolation.IS_WIN else 0
    t0 = time.monotonic()
    proc = subprocess.Popen(runner_command(job_file), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, env=isolation.clean_env(job_dir), cwd=str(job_dir),
                            creationflags=flags)
    try:
        if job is not None:
            if not job.assign(int(proc._handle)):  # type: ignore[attr-defined]
                payload["job_object"] = False
            isolation.resume_process(int(proc._handle))  # type: ignore[attr-defined]
        timed_out = False
        deadline = t0 + cfg["timeout_seconds"] + 30  # + start-up of the runtime
        while proc.poll() is None:
            if time.monotonic() > deadline or (cancel is not None and cancel.is_set()):
                timed_out = time.monotonic() > deadline
                proc.kill()
                break
            time.sleep(0.1)
        raw = (proc.stdout.read() if proc.stdout else b"").decode("utf-8", "replace")
        proc.wait(10)
        res_file = job_dir / "result.json"
        if res_file.exists():
            res = json.loads(res_file.read_text("utf-8"))
        else:
            res = {"ok": False, "stdout": "", "isolation": {}, "error": (
                f"The code took longer than {cfg['timeout_seconds']} s and was stopped." if timed_out else
                "Cancelled." if cancel is not None and cancel.is_set() else
                f"The code used more than {cfg['timeout_seconds']} s of CPU time and was stopped."
                if proc.returncode == -24 else
                f"The code runner stopped (memory or CPU limit, exit code {proc.returncode}).")}
            res["log"] = raw[-1500:]
        res["timed_out"] = timed_out
        res.setdefault("isolation", {})["job_object"] = payload["job_object"]
        res["isolation"]["platform"] = sys.platform
        res["seconds"] = round(time.monotonic() - t0, 2)
        return res
    finally:
        if proc.poll() is None:
            proc.kill()
        if job is not None:
            job.close()
        shutil.rmtree(job_dir, ignore_errors=True)


def _snapshot(folder: Path) -> dict[Path, tuple[float, int]]:
    if not folder.is_dir():
        return {}
    return {p: (p.stat().st_mtime, p.stat().st_size) for p in folder.rglob("*") if p.is_file()}


@tool("run_python", tier=2, risk="create", group="code", classify=_tier,
      summarize=lambda a: "Run Python analysis" + (f" on {Path(a.inputs[0]).name}" if a.inputs else ""))
def run_python(ctx: ToolContext, a: RunPythonArgs) -> ToolResult:
    """Run Python for analysis, statistics or charts that other tools cannot do. Sandboxed: no network, reads only
    the given/approved files, writes only to its output folder."""
    cfg = limits(ctx.settings)
    if not cfg.get("enabled", True):
        return ToolResult(False, "The code runner is turned off in Settings → Code runner")
    inputs = [ctx.path(p, must_exist=True) for p in a.inputs]
    out_dir = ctx.path(a.output_folder, for_write=True) if a.output_folder else \
        ctx.path(str(_default_folder(ctx, inputs)), for_write=True)
    existed = out_dir.exists()
    if existed and not out_dir.is_dir():
        return ToolResult(False, f"{out_dir.name} is a file; choose a folder for the results")
    before = _snapshot(out_dir)
    if len(before) > MAX_EXISTING_FILES or sum(s for _, s in before.values()) > MAX_EXISTING_BYTES:
        return ToolResult(False, "The output folder already holds many files; use a new folder for the results")
    tier = 3 if before else 2
    op = ctx.begin_op("run_python", tier, a.model_dump())
    for p in before:  # an existing folder: keep a copy of what the code could change
        op.backup(p, "modified")
    out_dir.mkdir(parents=True, exist_ok=True)
    if not existed:
        op.created(out_dir)
    ctx.progress("Running Python in the sandbox…")
    res = execute(a.code, [str(p) for p in inputs], out_dir, [str(r) for r in ctx.sandbox.roots()], cfg,
                  ctx.cancel)
    after = _snapshot(out_dir)
    created = sorted(p for p in after if p not in before)
    # forget the copies of files the code did not change
    op.files = [r for r in op.files if not (r.action == "modified" and r.sha256_before
                                             and Path(r.path).exists() and fingerprint(Path(r.path)) == r.sha256_before)]
    changed = [Path(r.path) for r in op.files if r.action == "modified"]
    for p in sorted(set(created) | {q.parent for q in created if q.parent != out_dir}, key=lambda q: len(q.parts)):
        if p not in before and (p.is_dir() or p in created):
            op.created(p)  # parents first: undo runs in reverse, so files go before their folders
    files = [str(p) for p in created + changed]
    data = {"stdout": res.get("stdout", ""), "output_folder": str(out_dir),
            "files": [str(p.relative_to(out_dir)) for p in created + changed], "seconds": res.get("seconds"),
            "isolation": res.get("isolation", {})}
    if not res.get("ok"):
        data["error"] = res.get("error")
        if not files and not existed:
            shutil.rmtree(out_dir, ignore_errors=True)
            op.files = [r for r in op.files if r.path != str(out_dir)]
        msg = "The Python code failed: " + str(res.get("error") or "unknown error").strip().splitlines()[-1][:300]
        if ctx.settings.get("code_runner.online_help", "off") in ("ask", "auto"):
            msg += " (ask_online_for_code can ask the online model for better code)"
        op_id = op.commit(msg, ok=False) if files else None
        return ToolResult(False, msg, data=data, outputs=files, op_id=op_id)
    msg = f"Ran Python in {data['seconds']} s" + (f"; wrote {len(files)} file(s) to {out_dir.name}" if files else "")
    preview = {"kind": "code", "language": "python", "code": a.code, "stdout": data["stdout"][:4000],
               "files": data["files"], "path": str(out_dir)}
    png = next((p for p in created + changed if p.suffix.lower() == ".png" and p.stat().st_size <= 2_000_000), None)
    if png is not None:  # show the first chart right in the preview
        import base64

        preview["image"] = "data:image/png;base64," + base64.b64encode(png.read_bytes()).decode("ascii")
        preview["image_name"] = png.name
    return ToolResult(True, msg, data=data, outputs=files, preview=preview, op_id=op.commit(msg))
