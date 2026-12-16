#!/usr/bin/env python3
"""A tiny stand-in for llama-server: /health + OpenAI-compatible /v1/chat/completions (streaming
and non-streaming, with native tool calls). Behaviour: if the last message is from the user and
tools are offered, call ``list_dir`` with path "."; otherwise answer with text."""
import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int)
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("-m")
ap.add_argument("--help-flag", action="store_true")
args, _unknown = ap.parse_known_args()
START = time.time()
# Optional scripted mode for UI end-to-end tests: FAKE_LLAMA_SCRIPT=steps.json where each step is
# {"tool": name, "args": {...}} or {"text": "..."}; one step is consumed per completion request.
import os  # noqa: E402

SCRIPT = json.load(open(os.environ["FAKE_LLAMA_SCRIPT"])) if os.environ.get("FAKE_LLAMA_SCRIPT") else None
# Demo pacing (scripts/record_demo.mjs): a step may carry "delay" (seconds before answering) and
# {"tools": [{"tool", "args"}, ...]} for parallel calls; FAKE_LLAMA_WORD_DELAY slows streamed text.
WORD_DELAY = float(os.environ.get("FAKE_LLAMA_WORD_DELAY", "0") or 0)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            if time.time() - START < 0.5:
                return self._json(503, {"error": "loading"})
            return self._json(200, {"status": "ok"})
        self._json(404, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(n))
        msgs = req["messages"]
        last = msgs[-1]
        tools = req.get("tools") or []
        call = None
        calls: list[dict] = []
        if SCRIPT is not None and tools:
            step = SCRIPT.pop(0) if SCRIPT else {"text": "All done."}
            time.sleep(float(step.get("delay", 0)))
            if "tool" in step or "tools" in step:
                for i, t in enumerate(step.get("tools") or [{"tool": step["tool"], "args": step["args"]}]):
                    calls.append({"id": f"call_{len(SCRIPT)}_{i}_{int(time.time()*1000)}", "type": "function",
                                  "function": {"name": t["tool"], "arguments": json.dumps(t["args"])}})
                call = calls[0]
                text = ""
            else:
                text = step["text"]
        elif last["role"] == "user" and tools and any(t["function"]["name"] == "list_dir" for t in tools):
            call = {"id": "call_fake1", "type": "function",
                    "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}}
            calls = [call]
            text = ""
        elif last["role"] == "tool":
            text = "I listed your workspace. It contains the files shown."
        else:
            text = "Hello from the fake model."
        base = {"id": "chatcmpl-1", "object": "chat.completion", "created": int(time.time()), "model": "local"}
        if not req.get("stream"):
            msg = {"role": "assistant", "content": text or None}
            if call:
                msg["tool_calls"] = calls
            return self._json(200, {**base, "choices": [{"index": 0, "message": msg,
                                                         "finish_reason": "tool_calls" if call else "stop"}]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def chunk(delta, finish=None):
            obj = {**base, "object": "chat.completion.chunk",
                   "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode())
            self.wfile.flush()

        chunk({"role": "assistant", "content": ""})
        if call:
            for i, c in enumerate(calls):
                chunk({"tool_calls": [{"index": i, "id": c["id"], "type": "function",
                                       "function": {"name": c["function"]["name"], "arguments": ""}}]})
                a = c["function"]["arguments"]
                chunk({"tool_calls": [{"index": i, "function": {"arguments": a[:5]}}]})
                chunk({"tool_calls": [{"index": i, "function": {"arguments": a[5:]}}]})
            chunk({}, "tool_calls")
        else:
            for word in text.split(" "):
                chunk({"content": word + " "})
                if WORD_DELAY:
                    time.sleep(WORD_DELAY)
            chunk({}, "stop")
        self.wfile.write(b"data: [DONE]\n\n")


if __name__ == "__main__":
    import sys

    if "--help" in sys.argv:
        print("usage: llama-server --no-webui --jinja -fa, --flash-attn [on|off|auto] -ctk, --cache-type-k -ctv, --cache-type-v")
        sys.exit(0)
    ThreadingHTTPServer((args.host, args.port), H).serve_forever()
