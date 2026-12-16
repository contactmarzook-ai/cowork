"""llama-server.exe sidecar lifecycle (SPEC §7.4)."""
from __future__ import annotations

import contextlib
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx
import psutil

from core.paths import IS_FROZEN, IS_WINDOWS, REPO_ROOT, data_dir, logs_dir, resources_dir
from core.settings import Settings

log = logging.getLogger(__name__)

READY_TIMEOUT_S = 180
BIN_NAME = "llama-server.exe" if IS_WINDOWS else "llama-server"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def find_binary() -> Path | None:
    env = os.environ.get("COWORK_LLAMA_BIN")
    cands = [Path(env)] if env else []
    cands += [resources_dir() / "bin" / BIN_NAME, REPO_ROOT / "resources" / "bin" / BIN_NAME]
    for c in cands:
        if c.is_file():
            return c
    found = shutil.which("llama-server")
    return Path(found) if found else None


GIB = 1024 ** 3
CREATE_NO_WINDOW = 0x08000000
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
FA_FLAGS = ("-fa", "--flash-attn")
FA_VALUES = ("on", "off", "auto")


def adapt_args(extra: list[str], help_text: str) -> list[str]:
    """Fit the speed flags (SPEC §41.4) to the llama-server build that is installed.

    * ``-fa``: newer builds take a value (``-fa on|off|auto``), older ones a bare switch; a build without flash
      attention drops it.
    * ``-ctk`` / ``-ctv``: dropped when the build has no KV-cache types. A quantized V cache needs flash
      attention, so ``-ctv`` goes too when ``-fa`` could not be kept.
    Other arguments are passed through unchanged.
    """
    has_fa = "--flash-attn" in help_text
    fa_value = has_fa and "[on|off|auto]" in help_text
    has_ct = "--cache-type-k" in help_text
    out: list[str] = []
    fa_kept = False
    i = 0
    while i < len(extra):
        a = extra[i]
        nxt = extra[i + 1] if i + 1 < len(extra) else None
        if a in FA_FLAGS:
            given = nxt if nxt in FA_VALUES else None
            if has_fa:
                fa_kept = given != "off"
                out += [a, given or "on"] if fa_value else ([a] if given in (None, "on", "auto") else [])
            i += 2 if given else 1
            continue
        if a in ("-ctk", "--cache-type-k", "-ctv", "--cache-type-v") and nxt is not None:
            if has_ct:
                out += [a, nxt]
            i += 2
            continue
        out.append(a)
        i += 1
    if not fa_kept:  # quantized V cache without flash attention fails to start on most builds
        j = 0
        while j < len(out) - 1:
            if out[j] in ("-ctv", "--cache-type-v") and out[j + 1] not in ("f16", "f32", "bf16"):
                del out[j:j + 2]
            else:
                j += 1
    return out


def helper_slots(settings: Settings, model: Path | None = None) -> int:
    """llama-server slots for parallel helpers (SPEC §34.6): 1 unless helpers are enabled. ``helpers.local_slots``
    0 = automatic: one extra slot per 2 GB of RAM still free after the model, at most 4 slots."""
    if not settings.get("helpers.enabled", False):
        return 1
    fixed = int(settings.get("helpers.local_slots") or 0)
    if fixed:
        return max(1, min(4, fixed))
    try:
        size = model.stat().st_size if model is not None else 0
    except OSError:
        size = 0
    spare = psutil.virtual_memory().available - size
    return 1 + max(0, min(3, int(spare // (2 * GIB))))


def auto_threads() -> int:
    phys = psutil.cpu_count(logical=False) or psutil.cpu_count() or 4
    return max(2, phys - 1) if phys > 4 else max(1, phys)


class _JobObject:
    """Windows Job Object that kills its processes when the backend dies (SPEC §2.1)."""

    def __init__(self) -> None:
        self.handle = None
        if not IS_WINDOWS:
            return
        try:  # pragma: no cover - windows only
            import win32job  # type: ignore

            self.handle = win32job.CreateJobObject(None, "")
            info = win32job.QueryInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation, info)
        except Exception:
            log.exception("Could not create job object")
            self.handle = None

    def assign(self, pid: int) -> None:
        if not self.handle:
            return
        try:  # pragma: no cover - windows only
            import win32api  # type: ignore
            import win32con  # type: ignore
            import win32job  # type: ignore

            h = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
            win32job.AssignProcessToJobObject(self.handle, h)
        except Exception:
            log.exception("Could not assign llama-server to job object")


class LlamaManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.state = "stopped"  # stopped|starting|ready|error|mock|no_model|sleeping
        self.slots = 1  # llama-server --parallel slots (parallel helpers, SPEC §34.6)
        self.error: str | None = None
        self.port: int | None = None
        self.model_file: str | None = None
        self.proc: subprocess.Popen | None = None
        self._lock = threading.RLock()
        self._job = _JobObject()
        self._log_fh = None
        self._help_text: str | None = None
        self._gen = 0  # increments on each start; stale startup threads bail out
        # SPEC §27.3 low-RAM: unload after llm.local.idle_unload_minutes without use, wake on the next request
        self.last_used = time.time()
        self.busy = 0
        self.wakes = 0

    # ---- info ----------------------------------------------------------
    @property
    def base_url(self) -> str | None:
        return f"http://127.0.0.1:{self.port}/v1" if self.port else None

    def status(self) -> dict:
        return {"state": self.state, "model": self.model_file, "port": self.port, "error": self.error,
                "binary": str(find_binary()) if find_binary() else None}

    # ---- model selection ---------------------------------------------
    def _pick_model(self) -> Path | None:
        models_dir = self.settings.models_dir()
        chosen = self.settings.get("llm.local.model_file")
        if chosen and (models_dir / chosen).is_file():
            return models_dir / chosen
        ggufs = sorted(models_dir.glob("*.gguf"), key=lambda p: p.stat().st_size)
        if ggufs:
            self.settings.update({"llm": {"local": {"model_file": ggufs[0].name}}})
            return ggufs[0]
        return None

    # ---- lifecycle -----------------------------------------------------
    def start_async(self) -> None:
        threading.Thread(target=self.start, name="llama-start", daemon=True).start()

    def start(self) -> None:
        with self._lock:
            self.stop()
            self._gen += 1
            gen = self._gen
            self.error = None
            binary = find_binary()
            model = self._pick_model()
            self.model_file = model.name if model else None
            if binary is None:
                self.state = "mock"
                log.warning("llama-server binary not found — running in mock LLM mode")
                return
            if model is None:
                self.state = "no_model"
                return
            self._kill_stale()
            self.port = free_port()
            cmd = self._build_cmd(binary, model)
            log.info("Starting llama-server: %s", " ".join(cmd))
            self._log_fh = open(logs_dir() / "llama.log", "ab")
            # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS: generation yields to Excel, Outlook and the UI,
            # so the laptop stays responsive while the model thinks (it still uses every idle cycle)
            flags = (CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS) if IS_WINDOWS else 0
            try:
                self.proc = subprocess.Popen(cmd, stdout=self._log_fh, stderr=subprocess.STDOUT,
                                             stdin=subprocess.DEVNULL, cwd=str(binary.parent), creationflags=flags)
            except OSError as e:
                self.state, self.error = "error", f"Could not start llama-server: {e}"
                return
            self._job.assign(self.proc.pid)
            (data_dir() / "llama.pid").write_text(f"{self.proc.pid}\n{binary}")
            self.state = "starting"
        self._wait_ready(gen)

    def _build_cmd(self, binary: Path, model: Path) -> list[str]:
        local = self.settings.get("llm.local", {})
        threads = int(local.get("threads") or 0) or auto_threads()
        extra = adapt_args([str(a) for a in (local.get("extra_args") or [])], self._help(binary))
        user_np = next((extra[i + 1] for i, a in enumerate(extra[:-1]) if a in ("-np", "--parallel")), None)
        auto = user_np is None
        self.slots = helper_slots(self.settings, model) if auto else max(1, int(user_np) if user_np.isdigit() else 1)
        # each automatic slot keeps the full context; a user's own --parallel keeps their -c as given
        ctx = int(local.get("ctx_size") or 16384) * (self.slots if auto else 1)
        cmd = [*self._launcher(binary), "--host", "127.0.0.1", "--port", str(self.port), "-m", str(model),
               "--alias", "local", "--jinja", "-c", str(ctx),
               "-t", str(threads), "-ngl", str(int(local.get("gpu_layers") or 0))]
        if "--no-webui" in self._help(binary):
            cmd.append("--no-webui")
        if auto and self.slots > 1:
            cmd += ["--parallel", str(self.slots)]
        cmd += extra
        return cmd

    @staticmethod
    def _launcher(binary: Path) -> list[str]:
        """A ``.py`` stand-in (tests / dev only) is run with the current interpreter."""
        if binary.suffix.lower() == ".py" and not IS_FROZEN:
            import sys

            return [sys.executable, str(binary)]
        return [str(binary)]

    def _help(self, binary: Path) -> str:
        if self._help_text is None:
            try:
                flags = CREATE_NO_WINDOW if IS_WINDOWS else 0
                out = subprocess.run([*self._launcher(binary), "--help"], capture_output=True, timeout=20, creationflags=flags)
                self._help_text = (out.stdout + out.stderr).decode(errors="replace")
            except Exception:
                self._help_text = ""
        return self._help_text

    def _wait_ready(self, gen: int) -> None:
        deadline = time.time() + READY_TIMEOUT_S
        url = f"http://127.0.0.1:{self.port}/health"
        while time.time() < deadline:
            if gen != self._gen:
                return
            proc = self.proc
            if proc is None or proc.poll() is not None:
                self.state = "error"
                self.error = "llama-server exited during startup. " + self._log_tail()
                return
            try:
                r = httpx.get(url, timeout=2, trust_env=False)
                if r.status_code == 200:
                    self.state = "ready"
                    log.info("llama-server ready on port %s with %s", self.port, self.model_file)
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        self.state, self.error = "error", "llama-server did not become ready in time. " + self._log_tail()

    def _log_tail(self, n: int = 1500) -> str:
        try:
            data = (logs_dir() / "llama.log").read_bytes()[-n:]
            return data.decode(errors="replace")
        except OSError:
            return ""

    def stop(self) -> None:
        with self._lock:
            proc, self.proc = self.proc, None
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            if self._log_fh:
                self._log_fh.close()
                self._log_fh = None
            try:
                (data_dir() / "llama.pid").unlink(missing_ok=True)
            except OSError:
                pass
            if self.state not in ("mock", "no_model"):
                self.state = "stopped"
            self.port = None

    # ---- low-RAM idle unload (SPEC §27.3) ---------------------------------
    def touch(self) -> None:
        self.last_used = time.time()

    @contextlib.contextmanager
    def use(self):
        """Mark the model in use (no idle unload meanwhile)."""
        with self._lock:
            self.busy += 1
        self.touch()
        try:
            yield
        finally:
            with self._lock:
                self.busy = max(0, self.busy - 1)
            self.touch()

    def idle_minutes(self) -> int:
        try:
            return max(0, int(self.settings.get("llm.local.idle_unload_minutes", 5) or 0))
        except (TypeError, ValueError):
            return 5

    def check_idle(self, now: float | None = None) -> bool:
        """Stop llama-server if it has been idle long enough. Returns True when it was put to sleep."""
        mins = self.idle_minutes()
        now = time.time() if now is None else now
        with self._lock:
            if mins <= 0 or self.state != "ready" or self.busy or now - self.last_used < mins * 60:
                return False
            if self.settings.get("llm.mode", "local") != "local":
                return False
            log.info("local model idle for %s min: unloading to save memory", mins)
            self.stop()
            self.state = "sleeping"
            return True

    def wake(self) -> bool:
        """Start llama-server again after an idle unload (blocking). Returns True if it had to wake."""
        with self._lock:
            if self.state != "sleeping":
                return False
            self.state = "starting"
            self.wakes += 1
        self.touch()
        self.start()
        self.touch()
        return True

    def restart_async(self) -> None:
        self.state = "starting"
        self.start_async()

    def _kill_stale(self) -> None:
        pid_file = data_dir() / "llama.pid"
        if not pid_file.exists():
            return
        try:
            pid_s, _, exe = pid_file.read_text().partition("\n")
            p = psutil.Process(int(pid_s))
            if "llama-server" in p.name().lower() and (not exe or os.path.normcase(p.exe()) == os.path.normcase(exe)):
                log.warning("Killing stale llama-server pid %s", pid_s)
                p.kill()
        except (ValueError, psutil.Error, OSError):
            pass
        pid_file.unlink(missing_ok=True)
