"""Process isolation for the code runner and MCP servers (SPEC §32.2).

Windows:
- **Job Object.** Memory cap, CPU-time cap, one active process (no child processes) for the code runner,
  kill-on-close (closing the handle ends the whole tree) and UI restrictions (no clipboard, desktop
  switching, global atoms or system settings).
- **Low integrity.** The code runner lowers its own token to Low integrity after its libraries are loaded.
  Windows then blocks every write except to folders labelled Low (its output and job folders).

Elsewhere: rlimits (address space, CPU time, no core files). The network is blocked inside the runner
process (socket layer + audit hook). There is no OS firewall rule, because that would need administrator
rights.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)

IS_WIN = sys.platform == "win32"
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
LOW_INTEGRITY_SID = "S-1-16-4096"


# ---------------------------------------------------------------------------
# Windows Job Objects
# ---------------------------------------------------------------------------
class Job:
    """A Windows Job Object. ``close()`` (or garbage collection of the handle) kills every process in it."""

    def __init__(self, handle: int, limits: dict):
        self.handle = handle
        self.limits = limits

    def assign(self, process_handle_or_pid: int, *, is_pid: bool = False) -> bool:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        h, opened = process_handle_or_pid, False
        if is_pid:
            # PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
            h = k32.OpenProcess(0x0100 | 0x0001 | 0x1000, False, process_handle_or_pid)
            opened = bool(h)
            if not h:
                return False
        try:
            return bool(k32.AssignProcessToJobObject(self.handle, h))
        finally:
            if opened:
                k32.CloseHandle(h)

    def close(self) -> None:
        if self.handle:
            import ctypes

            ctypes.WinDLL("kernel32").CloseHandle(self.handle)
            self.handle = 0

    def __del__(self):  # pragma: no cover - best effort
        try:
            self.close()
        except Exception:
            pass


def create_job(*, memory_mb: int | None = None, cpu_seconds: int | None = None, one_process: bool = False,
               ui_restrictions: bool = True) -> Job | None:
    """Create a kill-on-close Job Object with the given limits (None off Windows or on failure)."""
    if not IS_WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount",
                                                           "OtherOperationCount", "ReadTransferCount",
                                                           "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        h = k32.CreateJobObjectW(None, None)
        if not h:
            return None
        info = EXTENDED()
        flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        flags |= 0x0400  # JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION (no WER dialog)
        if memory_mb:
            flags |= 0x0200 | 0x0100  # JOB_MEMORY + PROCESS_MEMORY
            info.ProcessMemoryLimit = info.JobMemoryLimit = int(memory_mb) * 1024 * 1024
        if cpu_seconds:
            flags |= 0x0002  # JOB_OBJECT_LIMIT_PROCESS_TIME (100 ns units)
            info.BasicLimitInformation.PerProcessUserTimeLimit = int(cpu_seconds) * 10_000_000
        if one_process:
            flags |= 0x0008  # JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            info.BasicLimitInformation.ActiveProcessLimit = 1
        info.BasicLimitInformation.LimitFlags = flags
        if not k32.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):  # Extended
            log.warning("SetInformationJobObject failed: %s", ctypes.get_last_error())
            k32.CloseHandle(h)
            return None
        if ui_restrictions:
            ui = wintypes.DWORD(0x01 | 0x02 | 0x04 | 0x08 | 0x10 | 0x20 | 0x40 | 0x80)  # all JOB_OBJECT_UILIMIT_*
            k32.SetInformationJobObject(h, 4, ctypes.byref(ui), ctypes.sizeof(ui))  # BasicUIRestrictions
        return Job(h, {"memory_mb": memory_mb, "cpu_seconds": cpu_seconds, "one_process": one_process})
    except Exception as e:  # never break a run because isolation is unavailable
        log.warning("Job Object unavailable: %s", e)
        return None


def resume_process(process_handle: int) -> None:
    import ctypes

    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
    ntdll.NtResumeProcess(process_handle)


def contain_pid(pid: int, *, memory_mb: int | None = None) -> Job | None:
    """Put an already running process (an MCP server) into its own kill-on-close Job Object."""
    job = create_job(memory_mb=memory_mb, ui_restrictions=True)
    if job is None:
        return None
    if job.assign(pid, is_pid=True):
        return job
    job.close()
    return None


# ---------------------------------------------------------------------------
# Low integrity (Windows)
# ---------------------------------------------------------------------------
def label_low(folder: Path) -> bool:
    """Label a folder (and what is created in it) Low integrity, so a Low-integrity process may write there."""
    if not IS_WIN:
        return False
    try:
        r = subprocess.run(["icacls", str(folder), "/setintegritylevel", "(OI)(CI)low"], capture_output=True,
                           timeout=20, creationflags=CREATE_NO_WINDOW)
        return r.returncode == 0
    except Exception as e:
        log.warning("icacls failed: %s", e)
        return False


def lower_own_integrity() -> bool:
    """Drop the current process token to Low integrity (one way: it cannot be raised again)."""
    if not IS_WIN:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class SID_AND_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        adv.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
        adv.GetLengthSid.argtypes = [ctypes.c_void_p]
        adv.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        tok = wintypes.HANDLE()
        if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0080 | 0x0008, ctypes.byref(tok)):  # ADJUST_DEFAULT|QUERY
            return False
        sid = ctypes.c_void_p()
        if not adv.ConvertStringSidToSidW(LOW_INTEGRITY_SID, ctypes.byref(sid)):
            return False
        label = SID_AND_ATTRIBUTES(sid, 0x20)  # SE_GROUP_INTEGRITY
        ok = adv.SetTokenInformation(tok, 25, ctypes.byref(label),  # TokenIntegrityLevel
                                     ctypes.sizeof(label) + adv.GetLengthSid(sid))
        k32.LocalFree(sid)
        k32.CloseHandle(tok)
        return bool(ok)
    except Exception:
        return False


def integrity_level() -> str:
    """'low' / 'medium' / 'high' / 'system' for this process on Windows, '' elsewhere."""
    if not IS_WIN:
        return ""
    try:
        r = subprocess.run(["whoami", "/groups"], capture_output=True, text=True, timeout=20,
                           creationflags=CREATE_NO_WINDOW)
        for lvl in ("Low", "Medium", "High", "System"):
            if f"Mandatory Label\\{lvl} Mandatory Level" in r.stdout:
                return lvl.lower()
    except Exception:
        pass
    return "unknown"


# ---------------------------------------------------------------------------
# POSIX limits (applied inside the child)
# ---------------------------------------------------------------------------
def posix_limits(memory_mb: int | None, cpu_seconds: int | None) -> bool:
    if IS_WIN:
        return False
    try:
        import resource

        if memory_mb:
            b = int(memory_mb) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (b, b))
        if cpu_seconds:
            resource.setrlimit(resource.RLIMIT_CPU, (int(cpu_seconds), int(cpu_seconds) + 5))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        return True
    except Exception:
        return False


def clean_env(job_dir: Path) -> dict:
    """A minimal environment for the code runner: no proxies, secrets or user site-packages."""
    keep = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE", "OS")
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    dead = "http://127.0.0.1:9"  # nothing listens on the discard port: any HTTP client fails fast
    env.update({"TEMP": str(job_dir), "TMP": str(job_dir), "TMPDIR": str(job_dir), "HOME": str(job_dir),
                "USERPROFILE": str(job_dir), "MPLCONFIGDIR": str(job_dir / "mpl"), "MPLBACKEND": "Agg",
                "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
                "HTTP_PROXY": dead, "HTTPS_PROXY": dead, "http_proxy": dead, "https_proxy": dead,
                "NO_PROXY": "", "COWORK_SANDBOXED": "1"})
    return env
