"""A tiny stdio MCP server for tests and for trying the MCP client by hand.

    {"servers": [{"id": "echo", "command": "python", "args": ["path/to/mcp_echo_server.py"],
                  "default_tier": 1, "tool_tiers": {"write_note": 2}}]}
"""
from __future__ import annotations

import asyncio
import sys

try:
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # older SDKs
    from mcp.server.fastmcp import FastMCP as _Server

app = _Server("echo")
NOTES: list[str] = []


@app.tool()
def echo(text: str) -> str:
    """Repeat the text back."""
    return f"echo: {text}"


@app.tool()
def add(a: float, b: float) -> float:
    """Add two numbers."""
    return a + b


@app.tool()
def write_note(note: str) -> str:
    """Store a note (a side effect)."""
    NOTES.append(note)
    return f"stored note #{len(NOTES)}"


@app.tool()
async def slow(seconds: float) -> str:
    """Sleep, then answer."""
    await asyncio.sleep(seconds)
    return "done"


@app.tool()
def fail() -> str:
    """Always fails."""
    raise RuntimeError("boom from the server")


if __name__ == "__main__":
    import os
    import time

    time.sleep(float(os.environ.get("ECHO_STARTUP_DELAY", "0")))  # tests: a slow-starting server
    print("echo server starting", file=sys.stderr, flush=True)
    app.run()
