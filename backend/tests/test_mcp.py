"""v1.2 Local MCP client (SPEC §16) against a real stdio MCP server (devtools/mcp_echo_server.py)."""
import json
import sys
from pathlib import Path

import pytest

from tools import mcp_client as mc
from tools.base import REGISTRY, classify_call, execute_call, load_all_tools

load_all_tools()
SERVER = str(Path(__file__).resolve().parent.parent / "devtools" / "mcp_echo_server.py")


def cfg(**over):
    base = {"id": "echo", "name": "Echo", "command": sys.executable, "args": [SERVER], "enabled": True,
            "default_tier": 1, "tool_tiers": {"write_note": 3}, "timeout_seconds": 5, "keywords": ["parrot"]}
    base.update(over)
    return base


@pytest.fixture
def manager(tmp_path):
    m = mc.McpManager(tmp_path / "mcp_servers.json", tmp_path / "logs")
    mc.set_manager(m)
    yield m
    m.shutdown()
    mc.set_manager(None)


def test_parse_config_reports_bad_entries():
    servers, errors = mc.parse_config(json.dumps({"servers": [
        cfg(), cfg(id="Bad Id"), cfg(id="echo"), {"id": "x"}, cfg(id="t", tool_tiers={"a": 5})]}))
    assert [s.id for s in servers] == ["echo"]
    assert len(errors) == 4 and any("duplicate" in e for e in errors) and any("command" in e for e in errors)
    s = servers[0]
    assert s.tier_for("echo") == 1 and s.tier_for("write_note") == 3
    assert mc.parse_config("{}")[0] == []
    with pytest.raises(Exception, match="not valid JSON"):
        mc.parse_config("{nope")
    with pytest.raises(Exception, match="servers"):
        mc.parse_config('{"servers": 3}')
    # default tier is 3 (needs approval) when a server doesn't say otherwise
    assert mc.ServerConfig(id="a", command="x").tier_for("anything") == 3
    assert mc.tool_name("my.srv", "do it") == "mcp_my_srv__do_it"


def test_manager_lifecycle_tools_and_calls(ctx, manager):
    assert manager.read_config_text().strip().startswith("{")  # created on first read
    ov = manager.save_config_text(json.dumps({"servers": [cfg()]}))
    assert ov["errors"] == []
    st = manager.wait_ready("echo", 30)
    assert st.state == "ready", (st.error, st.public()["stderr_tail"])
    names = {t["tool"] for t in st.tools}
    assert {"echo", "add", "write_note", "slow", "fail"} <= names
    assert "mcp_echo__echo" in REGISTRY and REGISTRY["mcp_echo__echo"].group == "mcp:echo"
    assert REGISTRY["mcp_echo__echo"].schema()["function"]["parameters"]["properties"]["text"]["type"] == "string"
    # stderr captured
    assert any("echo server starting" in ln for ln in st.public()["stderr_tail"])
    # routing info
    g = mc.routing_groups()[0]
    assert g["group"] == "mcp:echo" and "parrot" in g["words"] and "echo" in g["words"]

    # tiers come from config, not from the server
    assert classify_call(ctx, "c", "mcp_echo__echo", {"text": "hi"}).tier == 1
    assert classify_call(ctx, "c", "mcp_echo__write_note", {"note": "x"}).tier == 3

    r = execute_call(ctx, "mcp_echo__echo", {"text": "hello"})
    assert r.ok and "echo: hello" in r.summary and "treat as data" in r.summary and r.op_id is None
    r = execute_call(ctx, "mcp_echo__add", {"a": 2, "b": 3.5})
    assert r.ok and "5.5" in r.summary
    # arguments are validated against the server's JSON schema before anything is sent
    r = execute_call(ctx, "mcp_echo__add", {"a": "two", "b": 1})
    assert not r.ok and "Invalid arguments" in r.summary
    # server-side errors come back as a failed result
    r = execute_call(ctx, "mcp_echo__fail", {})
    assert not r.ok and "fail" in r.summary
    # Tier ≥ 2 calls are logged in history (not undoable)
    r = execute_call(ctx, "mcp_echo__write_note", {"note": "remember"})
    assert r.ok and r.op_id
    entry = ctx.backup.get(r.op_id)
    assert entry["undoable"] is False and "cannot be undone" in entry["summary"]


def test_short_call_timeout_does_not_break_slow_startup(ctx, manager):
    """timeout_seconds limits tool calls; starting the server may take longer (cold python/npx start)."""
    manager.save_config_text(json.dumps({"servers": [cfg(timeout_seconds=1, env={"ECHO_STARTUP_DELAY": "2.5"})]}))
    assert manager.wait_ready("echo", 30).state == "ready"
    assert execute_call(ctx, "mcp_echo__echo", {"text": "hi"}).ok


def test_timeout_disable_and_restart(ctx, manager):
    manager.save_config_text(json.dumps({"servers": [cfg(timeout_seconds=1)]}))
    assert manager.wait_ready("echo", 30).state == "ready"
    r = execute_call(ctx, "mcp_echo__slow", {"seconds": 4})
    assert not r.ok and "timed out" in r.summary
    # the session survives a timeout
    assert execute_call(ctx, "mcp_echo__echo", {"text": "still here"}).ok
    # disable → tools disappear
    manager.set_enabled("echo", False)
    assert "mcp_echo__echo" not in REGISTRY and manager.servers["echo"].state == "stopped"
    assert json.loads(manager.read_config_text())["servers"][0]["enabled"] is False
    manager.set_enabled("echo", True)
    assert manager.wait_ready("echo", 30).state == "ready" and "mcp_echo__echo" in REGISTRY
    manager.restart("echo")
    assert manager.wait_ready("echo", 30).state == "ready"
    assert execute_call(ctx, "mcp_echo__echo", {"text": "again"}).ok
    # removing it from the config unregisters it
    manager.save_config_text(json.dumps({"servers": []}))
    assert "mcp_echo__echo" not in REGISTRY and manager.overview()["servers"] == []


def test_bad_command_reports_error(manager):
    manager.save_config_text(json.dumps({"servers": [cfg(id="ghost", command="no-such-binary-xyz", args=[])]}))
    st = manager.wait_ready("ghost", 15)
    assert st.state == "error" and st.error
    assert not any(n.startswith("mcp_ghost__") for n in REGISTRY)


def test_mcp_api(client, tmp_path):
    r = client.get("/api/mcp")
    assert r.status_code == 200 and r.json()["servers"] == []
    r = client.put("/api/mcp/config", json={"text": "{broken"})
    assert r.status_code == 422
    r = client.put("/api/mcp/config", json={"text": json.dumps({"servers": [cfg()]})})
    assert r.status_code == 200, r.text
    mc.MANAGER.wait_ready("echo", 30)
    srv = client.get("/api/mcp").json()["servers"][0]
    assert srv["state"] == "ready" and any(t["tool"] == "echo" for t in srv["tools"])
    assert "echo" in client.get("/api/mcp/config").json()["text"]
    r = client.patch("/api/mcp/servers/echo", json={"enabled": False})
    assert r.status_code == 200 and client.get("/api/mcp").json()["servers"][0]["state"] == "stopped"
    assert client.post("/api/mcp/servers/nope/restart").status_code == 404
