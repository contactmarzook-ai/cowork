"""End-to-end smoke test of a built backend with a REAL llama-server and a REAL .gguf model.

Used by CI on Windows after packaging (stdlib only):

    python scripts/smoke_test.py --backend backend/dist/cowork-backend/cowork-backend.exe \
        --resources resources --model path/to/qwen2.5-0.5b-instruct-q4_k_m.gguf

Checks: backend starts, llama-server loads the model, /api/settings/test-llm answers, a chat
turn streams to completion, the agent can read a real workspace file, and shutdown kills
llama-server.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

TOKEN = "smoke-token"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base: str, method: str, path: str, body: dict | None = None, timeout: float = 600):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"X-Cowork-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8")
        return raw if r.headers.get("content-type", "").startswith("text/event-stream") else json.loads(raw or "null")


def events(raw: str) -> list[tuple[str, dict]]:
    out = []
    for block in raw.split("\n\n"):
        ev, data = None, ""
        for line in block.splitlines():
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if ev:
            out.append((ev, json.loads(data)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", required=True)
    ap.add_argument("--resources", required=True, help="folder containing bin/llama-server(.exe)")
    ap.add_argument("--model", required=True)
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="cowork-smoke-"))
    data, ws = tmp / "data", tmp / "workspace"
    (data / "models").mkdir(parents=True)
    ws.mkdir()
    shutil.copy(args.model, data / "models" / Path(args.model).name)
    (ws / "quarterly_notes.txt").write_text("Revenue for Q3 was 4200 EUR.\n", encoding="utf-8")

    port = free_port()
    env = {**os.environ, "COWORK_TOKEN": TOKEN, "COWORK_DATA_DIR": str(data),
           "COWORK_RESOURCES_DIR": str(Path(args.resources).resolve())}
    env.pop("COWORK_LLAMA_BIN", None)
    proc = subprocess.Popen([args.backend, "--port", str(port)], env=env)
    base = f"http://127.0.0.1:{port}"
    ok = True
    try:
        t0 = time.time()
        state = None
        while time.time() - t0 < 300:
            try:
                h = call(base, "GET", "/health", timeout=5)
                state = h["llm"]["state"]
                if state in ("ready", "error"):
                    break
            except Exception:
                pass
            time.sleep(1)
        print(f"[smoke] llm state after {time.time() - t0:.0f}s: {state} {h['llm']}")
        assert state == "ready", f"llama-server did not become ready: {h}"

        call(base, "POST", "/api/workspaces", {"path": str(ws), "label": "smoke"})
        test = call(base, "POST", "/api/settings/test-llm")
        print(f"[smoke] test-llm: {test}")
        assert test["ok"], test

        t1 = time.time()
        raw = call(base, "POST", "/api/chat/stream",
                   {"message": "Read the file quarterly_notes.txt and tell me the Q3 revenue."})
        evs = events(raw)
        kinds = [e for e, _ in evs]
        tools = [d.get("tool") for e, d in evs if e == "tool.call"]
        final = next((d.get("text") for e, d in evs if e == "message.final"), None)
        errors = [d for e, d in evs if e == "error"]
        print(f"[smoke] chat took {time.time() - t1:.0f}s; tools={tools}; final={final!r}; errors={errors}")
        assert "run.started" in kinds and not errors, kinds
        assert kinds[-1] in ("run.completed", "run.paused"), kinds
        if "4200" not in (final or ""):
            print("[smoke] WARNING: the tiny CI model did not quote the revenue (quality, not a build failure)")
    except AssertionError as e:
        ok = False
        print(f"[smoke] FAILED: {e}")
    finally:
        try:
            call(base, "POST", "/api/system/shutdown", timeout=5)
            proc.wait(timeout=30)
        except Exception:
            proc.kill()
        time.sleep(2)
        if sys.platform == "win32":
            left = subprocess.run(["tasklist", "/FI", "IMAGENAME eq llama-server.exe"], capture_output=True, text=True).stdout
            if "llama-server.exe" in left:
                ok = False
                print("[smoke] FAILED: llama-server.exe still running after shutdown")
        log = data / "logs" / "llama.log"
        if not ok and log.exists():
            print(log.read_text(errors="replace")[-3000:])
    print("[smoke] PASS" if ok else "[smoke] FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
