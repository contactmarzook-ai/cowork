"""The code runner's child side: ``cowork-backend --run-script <job.json>`` (SPEC §32.1).

It runs in its own process (Job Object on Windows, rlimits elsewhere). It first loads pandas, numpy,
openpyxl and matplotlib, then installs guards and only then runs the model's code:
- **audit hook:** no network, no subprocesses, no native-library loading, no registry writes;
  reads only inside the approved folders (+ the runtime); writes only inside the output folder;
- **Windows:** the token drops to Low integrity, so the OS itself refuses writes outside the
  Low-labelled output and job folders.

The result (stdout, error, isolation report) is written to ``result.json`` next to the job file.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import traceback
from pathlib import Path

MAX_STDOUT = 8000
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC
_BLOCKED_PREFIXES = ("socket.", "subprocess.", "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.fork",
                     "os.forkpty", "os.startfile", "os.kill", "os.killpg", "ctypes.dlopen", "ctypes.dlsym",
                     "_winapi.CreateProcess", "pty.spawn", "webbrowser.open", "urllib.Request",
                     "http.client.connect", "ftplib.", "smtplib.", "imaplib.", "poplib.", "telnetlib.", "nntplib.")
_WRITE_EVENTS = ("os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.truncate", "os.utime", "os.link",
                 "os.symlink", "shutil.rmtree", "shutil.copyfile", "shutil.copymode", "shutil.copystat",
                 "shutil.copytree", "shutil.make_archive", "shutil.unpack_archive")


class Blocked(PermissionError):
    pass


def _norm(p) -> str:
    if isinstance(p, bytes):
        p = os.fsdecode(p)
    return os.path.normcase(os.path.realpath(os.path.abspath(os.fspath(p))))


def _within(path: str, roots: list[str]) -> bool:
    return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in roots)


def install_guards(read_roots: list[str], write_roots: list[str]) -> None:
    reads = [_norm(r) for r in read_roots if r]
    writes = [_norm(r) for r in write_roots if r]
    reads += writes
    state = {"busy": False}

    def hook(event: str, args: tuple) -> None:
        if state["busy"]:
            return
        if event.startswith(_BLOCKED_PREFIXES) or (event.startswith("winreg.") and any(
                w in event for w in ("Set", "Create", "Delete", "Save", "Load", "Connect"))):
            what = "Network access" if event.startswith(("socket.", "urllib.", "http.")) else "This action"
            raise Blocked(f"{what} is blocked in the code runner ({event})")
        try:
            state["busy"] = True
            if event == "open":
                path, mode, flags = (list(args) + [None, None, None])[:3]
                if isinstance(path, int) or path is None:
                    return
                write = (isinstance(mode, str) and any(c in mode for c in "wax+")) or \
                        (mode is None and isinstance(flags, int) and flags & _WRITE_FLAGS)
                n = _norm(path)
                if write and not _within(n, writes):
                    raise Blocked(f"Writing outside the output folder is blocked: {path}")
                if not write and not _within(n, reads):
                    raise Blocked(f"Reading outside the approved folders is blocked: {path}")
            elif event in ("os.listdir", "os.scandir") and args and args[0] not in (None, ".", b"."):
                if not isinstance(args[0], int) and not _within(_norm(args[0]), reads):
                    raise Blocked(f"Listing outside the approved folders is blocked: {args[0]}")
            elif event == "os.rename" or event in _WRITE_EVENTS:
                for p in args[:2] if event in ("os.rename", "os.link", "os.symlink", "shutil.copyfile",
                                               "shutil.copytree") else args[:1]:
                    if isinstance(p, (str, bytes, os.PathLike)) and not _within(_norm(p), writes):
                        raise Blocked(f"Changing files outside the output folder is blocked: {p}")
        finally:
            state["busy"] = False

    sys.addaudithook(hook)


def _runtime_roots() -> list[str]:
    roots = {sys.prefix, sys.base_prefix, getattr(sys, "_MEIPASS", ""), os.path.dirname(sys.executable)}
    roots.update(p for p in sys.path if p and os.path.isdir(p))
    try:
        import matplotlib

        roots.add(matplotlib.get_data_path())
    except Exception:
        pass
    if sys.platform == "win32":
        roots.add(os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "Fonts"))
    else:
        roots.update(("/usr/share/fonts", "/usr/local/share/fonts", "/etc/fonts", "/usr/share/zoneinfo"))
    return [r for r in roots if r]


def child_main(job_path: str) -> int:
    job_file = Path(job_path)
    job_dir = job_file.parent
    job = json.loads(job_file.read_text("utf-8"))
    out_dir = Path(job["output_dir"])
    result: dict = {"ok": False, "stdout": "", "error": None, "isolation": {}}
    iso = result["isolation"]

    from security import isolation

    iso["rlimits"] = isolation.posix_limits(job.get("memory_mb"), job.get("cpu_seconds"))
    # load the analysis libraries before the guards (they need native libraries and the runtime)
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import openpyxl  # noqa: F401
    import pandas as pd

    plt.figure()
    plt.close("all")  # builds the font cache now
    # Low integrity first: it needs ctypes, which the guards then block
    iso["low_integrity"] = isolation.lower_own_integrity() if job.get("low_integrity") else False
    install_guards(list(job.get("read_roots", [])) + _runtime_roots() + [str(job_dir)],
                   [str(out_dir), str(job_dir)])
    iso["guards"] = True
    iso["job_object"] = bool(job.get("job_object"))

    buf = io.StringIO()
    g = {"__name__": "__main__", "__builtins__": __builtins__, "pd": pd, "np": np, "plt": plt,
         "INPUTS": list(job.get("inputs", [])), "OUTPUT_DIR": str(out_dir)}
    try:
        os.chdir(out_dir)
        code = compile(job["code"], "<analysis>", "exec")
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            exec(code, g)  # noqa: S102 - the whole point; see the guards above
            if plt.get_fignums() and not any(out_dir.glob("*.png")):
                plt.savefig(out_dir / "chart.png", dpi=150, bbox_inches="tight")
        result["ok"] = True
    except MemoryError:
        result["error"] = f"The code ran out of the memory limit ({job.get('memory_mb')} MB)."
    except Blocked as e:
        result["error"] = str(e)
    except BaseException as e:  # SystemExit, KeyboardInterrupt and everything the code raises
        if isinstance(e, SystemExit) and e.code in (0, None):
            result["ok"] = True
        else:
            tb = traceback.format_exception(type(e), e, e.__traceback__)
            # keep only the frames of the model's code
            frames = [ln for ln in tb if "<analysis>" in ln or not ln.startswith("  File")]
            result["error"] = "".join(frames)[-3000:]
    out = buf.getvalue()
    result["stdout"] = out if len(out) <= MAX_STDOUT else out[:MAX_STDOUT] + "\n…[output truncated]"
    (job_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, default=str), "utf-8")
    return 0
