"""What this PC can do (SPEC §41.5): RAM, physical cores and GPU/Vulkan, turned into plain-language expectations.

Shown behind the ⓘ "What your PC can do" button in onboarding, Settings → Local models and the header. Detection is
offline and cheap; the GPU query (Windows: CIM) runs once per process and is cached.
"""
from __future__ import annotations

import ctypes.util
import functools
import os
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"

# the three profiles from the v2.9 brief; texts are shown as written
PROFILES = {
    "8gb_cpu": {
        "title": "8 GB RAM / CPU — 3B model (Q4_K_M)",
        "good": ["Deterministic Flows", "Excel cleanup", "Digital PDFs", "Outlook drafts", "Saved UI automations"],
        "slow": ["Heavy scanned invoices", "Ad-hoc web browsing"],
    },
    "16gb": {
        "title": "16 GB RAM / CPU or GPU — 7B model (Q4_K_M)",
        "good": ["Multi-step planning", "Contract comparisons", "Heavier local document analysis"],
        "slow": [],
    },
    "cloud": {
        "title": "Cloud Mode + Local PII Guard",
        "good": ["Messy scanned invoices", "Complex ad-hoc reasoning", "Unfamiliar web / desktop UI navigation"],
        "slow": [],
    },
}


def ram_gb() -> float:
    import psutil

    return round(psutil.virtual_memory().total / 1024 ** 3, 1)


def cores() -> tuple[int, int]:
    """(physical, logical) CPU cores; physical falls back to logical when Windows will not say."""
    import psutil

    logical = psutil.cpu_count(logical=True) or os.cpu_count() or 1
    physical = psutil.cpu_count(logical=False) or logical
    return int(physical), int(logical)


@functools.lru_cache(maxsize=1)
def gpu_names() -> tuple[str, ...]:
    names: list[str] = []
    try:
        if IS_WINDOWS:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }"],
                capture_output=True, text=True, timeout=8, creationflags=0x08000000)
            names = [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]
        else:
            drm = Path("/sys/class/drm")
            for card in sorted(drm.glob("card[0-9]")) if drm.exists() else []:
                vendor = (card / "device" / "vendor")
                if vendor.exists():
                    names.append({"0x10de": "NVIDIA GPU", "0x1002": "AMD GPU", "0x8086": "Intel GPU"}
                                 .get(vendor.read_text().strip(), "GPU"))
    except Exception:
        pass
    # virtual / remote display adapters cannot run a model
    skip = ("basic display", "basic render", "remote", "hyper-v", "virtual", "citrix", "vmware", "parsec")
    return tuple(n for n in names if not any(s in n.lower() for s in skip))


def vulkan_runtime() -> bool:
    """True when the Vulkan loader (vulkan-1.dll / libvulkan) is installed — GPU drivers ship it."""
    if IS_WINDOWS:
        sysdir = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "vulkan-1.dll"
        if sysdir.exists():
            return True
    return bool(ctypes.util.find_library("vulkan-1" if IS_WINDOWS else "vulkan"))


def llama_uses_gpu(binary: Path | None) -> bool:
    """The installed llama-server is a Vulkan build (ships ggml-vulkan next to it)."""
    if binary is None:
        return False
    d = Path(binary).parent
    return any(d.glob("ggml-vulkan*")) or any(d.glob("libggml-vulkan*"))


def detect(binary: Path | None = None) -> dict:
    physical, logical = cores()
    gpus = list(gpu_names())
    vk = vulkan_runtime()
    return {"ram_gb": ram_gb(), "physical_cores": physical, "logical_cores": logical,
            "gpu": {"names": gpus, "vulkan": vk and bool(gpus), "llama_gpu_build": llama_uses_gpu(binary)}}


def capability(hw: dict, mode: str = "local") -> dict:
    """Which profile fits this PC, with every profile listed so the user sees the whole picture."""
    ram = float(hw.get("ram_gb") or 0)
    gpu = bool((hw.get("gpu") or {}).get("vulkan"))
    current = "16gb" if ram >= 15 else "8gb_cpu"  # "16 GB" laptops report ~15.7 GB
    notes = []
    if ram < 7.5:
        notes.append(f"{ram:g} GB RAM is below 8 GB: local answers will be slow. Cloud Mode with the PII Guard is "
                     "recommended.")
    if hw.get("physical_cores", 0) and hw["physical_cores"] < 4:
        notes.append(f"{hw['physical_cores']} CPU cores: expect slower local answers.")
    if gpu and not (hw.get("gpu") or {}).get("llama_gpu_build"):
        notes.append("A GPU with Vulkan was found. Ask IT for the Vulkan build of Star Desk to use it.")
    elif gpu:
        notes.append("Your GPU is used for the local model.")
    profiles = [{"id": k, **v, "current": k == current} for k, v in PROFILES.items()]
    return {"current": current, "mode": mode, "gpu": gpu, "notes": notes, "profiles": profiles,
            "cloud_recommended_for": PROFILES["cloud"]["good"]}
