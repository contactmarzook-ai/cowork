"""Startup progress markers for the splash screen (SPEC §28)."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from core import startup

MAIN = Path(__file__).resolve().parent.parent / "main.py"


def test_step_prints_marker(capsys):
    for s in startup.STEPS:
        startup.step(s)
    assert capsys.readouterr().out.splitlines() == [f"@@startup {s}" for s in startup.STEPS]
    with pytest.raises(ValueError):
        startup.step("nope")


def test_delay_is_bounded(monkeypatch):
    monkeypatch.setenv("COWORK_STARTUP_DELAY", "oops")
    t = time.time()
    startup.test_delay()
    assert time.time() - t < 0.5


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_backend_reports_every_step_before_health(tmp_path):
    env = {**os.environ, "COWORK_DATA_DIR": str(tmp_path / "data"), "PYTHONUNBUFFERED": "1"}
    env.pop("COWORK_STARTUP_FAIL", None)
    port = _free_port()
    p = subprocess.Popen([sys.executable, str(MAIN), "--port", str(port), "--no-llama"], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=env, text=True)
    try:
        seen = []
        deadline = time.time() + 60
        while time.time() < deadline and "services" not in seen:
            line = p.stdout.readline()
            if not line:
                break
            if line.startswith("@@startup "):
                seen.append(line.split()[1])
        assert seen == list(startup.STEPS)
        for _ in range(50):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1, trust_env=False).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise AssertionError("health never answered")
    finally:
        p.terminate()
        p.wait(timeout=10)


def test_startup_failure_switch_exits_early(tmp_path):
    env = {**os.environ, "COWORK_DATA_DIR": str(tmp_path / "data"), "COWORK_STARTUP_FAIL": "1"}
    r = subprocess.run([sys.executable, str(MAIN), "--port", str(_free_port())], capture_output=True, text=True,
                       env=env, timeout=60)
    assert r.returncode == 3 and r.stdout.strip() == "@@startup boot"
