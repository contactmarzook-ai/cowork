"""v2.10: prompt-driven Visual Flows (SPEC §42): visual web / desktop runners, lock-in, zero-LLM replay,
highlight-only dry run, double-Esc abort."""
from __future__ import annotations

import http.server
import json
import os
import shutil
import threading
import time

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from core import visual
from core.errors import ValidationFailed
from core.flows import FlowStore, match_flow, normalize, steps_from_messages
from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse
from tools import desktop, visual_desktop
from tools.base import available_specs, classify_call, execute_call


@pytest.fixture(autouse=True)
def _reset():
    visual.reset()
    app = desktop.DemoBackend()
    desktop.set_backend(app)
    prov = visual_desktop.DemoProvider(app)
    visual_desktop.set_runner(visual_desktop.DesktopRunner(prov, visual_desktop.DemoGui(prov)))
    yield
    visual.reset()
    desktop.set_backend(None)
    visual_desktop.set_runner(None)


def _gui():
    return visual_desktop.runner().gui


def _app():
    return visual_desktop.runner().provider.app


@pytest.fixture
def ctx_vis(ctx):
    from core import online

    online.set_settings(ctx.settings)
    ctx.settings.update({"desktop": {"enabled": True}})
    ctx.thread_id = "t1"
    return ctx


# ---------------------------------------------------------------------------
# risk words → Tier 3
# ---------------------------------------------------------------------------
def test_high_risk_words_and_selectors():
    for label in ("Submit", "Pay now", "Delete invoice", "Send", "File return", "Place order", "Confirm payment"):
        assert visual.high_risk(label), label
    assert visual.high_risk(None, "#submitBtn")
    assert visual.high_risk("", "button[name=pay-now]")
    assert visual.high_risk("Go", "role=button[name=\"Send\"]")
    for label in ("Next", "Search", "Profile", "Submitted reports", "Filename", "Payee list", "Sender"):
        assert not visual.high_risk(label), label
    # a menu-bar "File" opens a menu; it files nothing
    assert not visual.high_risk("File", control_type="MenuItem")
    assert visual.high_risk("File", control_type="Button")
    assert not visual.high_risk()


# ---------------------------------------------------------------------------
# flow schema: mode + visual options
# ---------------------------------------------------------------------------
def test_flow_schema_mode_and_visual(tmp_path):
    f = normalize({"name": "Plain", "steps": []})
    assert f["mode"] == "background" and "visual" not in f
    v = normalize({"name": "Portal", "mode": "visual", "visual": {"slow_mo": 400},
                   "steps": [{"tool": "browser_click", "args": {"selector": "#go"}}]})
    assert v["mode"] == "visual" and v["visual"] == {"slow_mo": 400}
    assert normalize({"name": "Fast", "mode": "visual", "visual": {"slow_mo": 99999}})["visual"]["slow_mo"] == 2000
    assert normalize({"name": "Default", "mode": "visual"})["visual"]["slow_mo"] == visual.DEFAULT_SLOW_MO
    with pytest.raises(ValidationFailed):
        normalize({"name": "Bad", "mode": "screen-recorder"})
    with pytest.raises(ValidationFailed):
        normalize({"name": "Bad", "mode": "visual", "visual": {"slow_mo": "fast"}})
    st = FlowStore(tmp_path / "flows")
    st.save(v)
    st.save(f)
    assert {x["name"]: x["mode"] for x in st.list()} == {"Plain": "background", "Portal": "visual"}


def test_lock_in_uses_the_selector_that_ran():
    msgs = [AIMessage(content="", tool_calls=[{"id": "a", "name": "browser_click", "args": {"element": 4}},
                                              {"id": "b", "name": "browser_click", "args": {"element": 9}},
                                              {"id": "c", "name": "browser_read", "args": {}},
                                              {"id": "d", "name": "app_list_windows", "args": {}}]),
            ToolMessage(content=json.dumps({"ok": True, "summary": "Clicked",
                                            "data": {"locked_args": {"selector": "#next", "label": "Next"}}}),
                        tool_call_id="a"),
            ToolMessage(content=json.dumps({"ok": True, "summary": "Dry run",
                                            "data": {"highlight_only": True, "locked_args": {"selector": "#x"}}}),
                        tool_call_id="b"),
            ToolMessage(content=json.dumps({"ok": True, "summary": "3 controls"}), tool_call_id="c"),
            ToolMessage(content=json.dumps({"ok": True, "summary": "2 windows"}), tool_call_id="d")]
    steps = steps_from_messages(msgs)
    assert [s["tool"] for s in steps] == ["browser_click", "browser_read"]
    assert steps[0]["args"] == {"selector": "#next", "label": "Next"}  # not the element number


def test_match_flow_by_text_or_voice():
    flows = [{"id": "a", "name": "Vendor upload"}, {"id": "b", "name": "GST filing"},
             {"id": "c", "name": "Vendor upload weekly"}]
    assert match_flow("run vendor upload", flows)["id"] == "a"
    assert match_flow("Replay the GST filing flow.", flows)["id"] == "b"
    assert match_flow("please start flow gst-filing", flows)["id"] == "b"
    assert match_flow("run weekly", flows)["id"] == "c"
    assert match_flow("Run the vendor flow", flows) is None  # two flows: never guess
    assert match_flow("what is the GST filing deadline?", flows) is None
    assert match_flow("run", flows) is None


# ---------------------------------------------------------------------------
# abort handler (double-Esc)
# ---------------------------------------------------------------------------
def test_abort_all_stops_sessions_calls_hooks_and_killers():
    cancelled, killed = [], []
    visual.register_hook("thread", lambda tid: cancelled.append(("thread", tid)) or True)
    visual.register_hook("flow", lambda rid: cancelled.append(("flow", rid)) or True)
    visual.register_killer(lambda: killed.append(1))
    visual.begin("thread:t9", "web")
    visual.begin("flow:flow_abc", "desktop")
    st = visual.state()
    assert st["active"] and st["badge"] == visual.BADGE_TEXT and len(st["sessions"]) == 2
    out = visual.abort_all("Esc pressed twice")
    assert out["stopped"] == 2 and set(out["cancelled"]) == {"thread:t9", "flow:flow_abc"}
    assert ("thread", "t9") in cancelled and ("flow", "flow_abc") in cancelled and killed
    assert visual.state()["active"] is False and visual.state()["last_abort"]["reason"] == "Esc pressed twice"
    with pytest.raises(visual.VisualAborted):
        visual.check("thread:t9")
    with pytest.raises(visual.VisualAborted):
        visual.begin("thread:t9", "web")
    visual.release("thread:t9")  # the run ended: the next run starts clean
    visual.begin("thread:t9", "web")
    assert visual.state()["active"]


def test_visual_api_state_and_abort(client):
    r = client.get("/api/visual/state").json()
    assert r["active"] is False and r["badge"].startswith("Star Desk is controlling the mouse")
    assert r["banner"].startswith("Visual mode controls your mouse and browser on screen.")
    visual.begin("thread:zz", "web")
    assert client.get("/api/visual/state").json()["active"] is True
    out = client.post("/api/visual/abort", json={}).json()
    assert out["stopped"] == 1 and out["sessions"] == ["thread:zz"]
    assert client.get("/api/visual/state").json()["active"] is False


# ---------------------------------------------------------------------------
# desktop: accessibility tree → visible glide → click
# ---------------------------------------------------------------------------
def test_desktop_visual_off_unless_desktop_enabled(ctx):
    from core import online

    online.set_settings(ctx.settings)
    assert not any(s.group == visual.DESKTOP_GROUP for s in available_specs(None))
    ctx.settings.update({"desktop": {"enabled": True}})
    assert {s.name for s in available_specs({visual.DESKTOP_GROUP})} == {
        "app_list_windows", "app_read_window", "app_click", "app_type"}


def test_desktop_glide_click_type_and_lock(ctx_vis):
    r = execute_call(ctx_vis, "app_list_windows", {})
    assert r.ok and not any("Password Safe" in w for w in r.data["windows"])  # password manager never listed
    r = execute_call(ctx_vis, "app_read_window", {"window": "Demo Ledger"})
    assert r.ok and '#vendor' in r.data["controls"] and "(password field)" in r.data["controls"]
    assert "hunter2" not in json.dumps(r.data)
    lines = r.data["controls"].splitlines()
    n = {ln.split('"')[1]: int(ln.split("]")[0][1:]) for ln in lines if '"' in ln}
    r = execute_call(ctx_vis, "app_type", {"window": "Demo Ledger", "element": n["Vendor"], "text": "Acme"})
    assert r.ok, r.summary
    assert r.data["locked_args"] == {"window": "Demo Ledger — Invoices", "app": "demoledger.exe",
                                     "automation_id": "vendor", "control_type": "Edit", "label": "Vendor",
                                     "text": "Acme"}
    assert _app().vals["vendor"] == "Acme"
    moves = [c for c in _gui().calls if c[0] == "moveTo"]
    assert moves and moves[-1][3] == visual_desktop.GLIDE_S == 0.3  # a visible glide, not a jump
    # by the locked selector (what a flow replays), no element number needed
    assert execute_call(ctx_vis, "app_type", {"window": "Demo Ledger", "automation_id": "amount",
                                              "text": "4,500"}).ok
    r = execute_call(ctx_vis, "app_click", {"window": "Demo Ledger", "automation_id": "save"})
    assert r.ok and _app().status == "Saved Acme"
    clicks = [c for c in _gui().calls if c[0] == "click"]
    assert clicks[-1][1] == (200, 40 + 32 * 7 + 12)  # clicked the centre of the Save button's rectangle
    assert visual_desktop.runner().provider.outlined[-1] == "save"  # outlined before the click
    # passwords are never typed
    assert "password" in execute_call(ctx_vis, "app_type", {"window": "Demo Ledger", "automation_id": "password",
                                                            "text": "x"}).summary
    assert "No open window" in execute_call(ctx_vis, "app_read_window", {"window": "Password Safe"}).summary


def test_desktop_risky_clicks_are_tier3(ctx_vis):
    assert classify_call(ctx_vis, "c", "app_click", {"window": "Demo Ledger", "automation_id": "save"}).tier == 2
    assert classify_call(ctx_vis, "c", "app_click", {"window": "Demo Ledger", "name": "Submit return",
                                                     "control_type": "Button"}).tier == 3
    assert classify_call(ctx_vis, "c", "app_click", {"window": "Demo Ledger", "automation_id": "x",
                                                     "label": "Send"}).tier == 3
    # the live control's own name counts, whatever the model called it
    assert classify_call(ctx_vis, "c", "app_click", {"window": "Demo Ledger", "name": "File",
                                                     "control_type": "MenuItem"}).tier == 2


def test_desktop_highlight_only_never_clicks(ctx_vis):
    ctx_vis.extras["visual"] = {"highlight_only": True}
    r = execute_call(ctx_vis, "app_type", {"window": "Demo Ledger", "automation_id": "vendor", "text": "Nope"})
    assert r.ok and r.data["highlight_only"] and "nothing typed" in r.summary
    r = execute_call(ctx_vis, "app_click", {"window": "Demo Ledger", "automation_id": "clear"})
    assert r.ok and "not clicked" in r.summary
    assert not [c for c in _gui().calls if c[0] in ("click", "write")]
    assert [c for c in _gui().calls if c[0] == "moveTo"]  # the mouse still shows where it would click
    assert _app().vals["vendor"] == "" and _app().status == "Ready"


def test_desktop_abort_and_failsafe(ctx_vis):
    assert execute_call(ctx_vis, "app_read_window", {"window": "Demo Ledger"}).ok
    visual.abort_all()
    r = execute_call(ctx_vis, "app_click", {"window": "Demo Ledger", "automation_id": "save"})
    assert not r.ok and "Esc" in r.summary and not [c for c in _gui().calls if c[0] == "click"]
    visual.reset()

    class FailSafeException(Exception):
        pass

    def corner(*a, **k):
        raise FailSafeException("corner")

    _gui().moveTo = corner
    r = execute_call(ctx_vis, "app_click", {"window": "Demo Ledger", "automation_id": "save"})
    assert not r.ok and "corner" in r.summary
    assert visual.state()["last_abort"]["reason"] == "mouse moved into a screen corner"


# ---------------------------------------------------------------------------
# chat: the Visual toggle → run → save as Visual Flow → replay with zero LLM
# ---------------------------------------------------------------------------
def consume(gen):
    return [e for chunk in gen for e in parse_sse(chunk)]


def test_visual_tools_only_with_the_visual_toggle(container):
    c = container
    c.settings.update({"desktop": {"enabled": True}, "hitl": {"tier2_requires_approval": False}})
    model = ScriptedChatModel(script=[[("app_list_windows", {})], "ok"], calls=[])
    c.agent.llm_override = lambda: model
    tid = c.agent.create_thread()["thread_id"]
    ev = consume(c.agent.stream_chat(tid, "list windows"))
    res = [d for e, d in ev if e == "tool.result"]
    assert res and not res[0]["ok"] and "Visual mode is off" in res[0]["summary"]


def test_chat_to_visual_flow_replays_without_llm(client):
    c = client.container
    c.settings.update({"desktop": {"enabled": True}, "hitl": {"tier2_requires_approval": False}})
    model = ScriptedChatModel(script=[
        [("app_read_window", {"window": "Demo Ledger"})],
        [("app_type", {"window": "Demo Ledger", "element": 5, "text": "Acme Traders"})],
        [("app_type", {"window": "Demo Ledger", "element": 6, "text": "12,000"})],
        [("app_click", {"window": "Demo Ledger", "element": 8})],
        "Saved the invoice."], calls=[])
    c.agent.llm_override = lambda: model
    tid = c.agent.create_thread()["thread_id"]
    ev = consume(c.agent.stream_chat(tid, "add an invoice for Acme Traders in Demo Ledger", visual_mode=True))
    assert [d["ok"] for e, d in ev if e == "tool.result"] == [True] * 4, ev
    assert _app().status == "Saved Acme Traders"
    assert visual.state()["active"] is False  # the badge is gone once the run ends
    r = client.post(f"/api/flows/from-thread/{tid}", json={"name": "Add Acme invoice"})
    assert r.status_code == 200, r.text
    flow = r.json()
    assert flow["mode"] == "visual" and flow["visual"]["slow_mo"] == 250
    assert [s["args"].get("automation_id") for s in flow["steps"][1:]] == ["vendor", "amount", "save"]
    assert all("element" not in s["args"] for s in flow["steps"])

    _app().reset()
    _gui().calls.clear()

    def boom():
        raise AssertionError("a saved visual flow must not call the model")

    c.agent.llm_override = boom
    # typed or dictated "run the … flow" finds it with no model
    m = client.post("/api/flows/match", json={"text": "Run the Add Acme invoice flow"}).json()
    assert m["flow"]["id"] == flow["id"]
    # highlight-only dry run first: outlines, glides, clicks nothing
    ev = parse_sse(client.post(f"/api/flows/{flow['id']}/run", json={"highlight_only": True}).text)
    assert ev[-1][1]["ok"] and "approval.required" not in [e for e, _ in ev]
    assert "Highlight-only dry run" in next(d for e, d in ev if e == "message.final")["text"]
    assert _app().rows[-1].startswith("INV-002") and not [x for x in _gui().calls if x[0] == "click"]
    assert len([x for x in _gui().calls if x[0] == "moveTo"]) == 3
    # the real replay
    ev = parse_sse(client.post(f"/api/flows/{flow['id']}/run", json={}).text)
    assert ev[-1][1]["ok"] and ev[-1][1]["llm_calls"] == 0, ev
    assert _app().status == "Saved Acme Traders" and len(model.calls) == 5


def test_highlight_only_skips_background_changes(client, workspace):
    c = client.container
    c.settings.update({"desktop": {"enabled": True}})
    fid = client.post("/api/flows", json={"name": "Mixed", "mode": "visual", "steps": [
        {"tool": "write_text_file", "args": {"path": "x.txt", "content": "1"}},
        {"tool": "app_click", "args": {"window": "Demo Ledger", "automation_id": "clear"}}]}).json()["id"]
    ev = parse_sse(client.post(f"/api/flows/{fid}/run", json={"highlight_only": True}).text)
    status = [(d["step_id"], d["status"]) for e, d in ev if e == "step.updated"]
    assert ("s1", "skipped") in status and ("s2", "done") in status
    assert not (workspace / "x.txt").exists() and _app().status == "Ready"


def test_visual_flow_risky_step_waits_and_double_esc_stops_it(container):
    c = container
    c.settings.update({"desktop": {"enabled": True}, "hitl": {"tier2_requires_approval": False}})
    f = c.flows.save({"name": "Risky", "mode": "visual", "steps": [
        {"tool": "app_type", "args": {"window": "Demo Ledger", "automation_id": "vendor", "text": "Zed"}},
        {"tool": "app_click", "args": {"window": "Demo Ledger", "automation_id": "save", "label": "Submit"}},
        {"tool": "app_click", "args": {"window": "Demo Ledger", "automation_id": "clear"}}]})
    run_id, gen = c.flow_runner.stream(f["id"])
    events: list = []
    done = threading.Event()

    def pump():
        for chunk in gen:
            events.extend(parse_sse(chunk))
        done.set()

    threading.Thread(target=pump, daemon=True).start()
    t0 = time.time()
    while not any(e == "approval.required" for e, _ in events) and time.time() - t0 < 10:
        time.sleep(0.02)
    ap = next(d for e, d in events if e == "approval.required")
    assert ap["tier"] == 3 and ap["step_id"] == "s2"  # "Submit" asks first
    assert _app().vals["vendor"] == "Zed" and visual.state()["active"] is False  # waiting: no badge
    out = visual.abort_all("Esc pressed twice")
    assert f"flow:{run_id}" in out["cancelled"]
    assert done.wait(10)
    final = [d for e, d in events if e == "run.completed"][-1]
    assert final["cancelled"] and _app().status == "Ready"  # nothing after the abort was clicked
    assert "Esc pressed twice" in [d for e, d in events if e == "message.final"][-1]["text"]


def test_visual_settings_validate(container):
    s = container.settings
    s.update({"visual": {"slow_mo": 500}})
    assert s.get("visual.slow_mo") == 500 and s.get("visual.enabled") is True
    for bad in ({"slow_mo": -1}, {"slow_mo": True}, {"enabled": "yes"}, {"browser_path": 5}):
        with pytest.raises(ValidationFailed):
            s.update({"visual": bad})


# ---------------------------------------------------------------------------
# web: a real (headless) browser through Playwright
# ---------------------------------------------------------------------------
PAGE = """<!doctype html><html><head><title>Vendor Portal</title></head><body>
<h1>Upload invoice</h1>
<form id="f" onsubmit="event.preventDefault(); document.getElementById('st').textContent='Paid '+
 document.getElementById('vendor').value;">
<label for="vendor">Vendor name</label><input id="vendor" name="vendor">
<label for="pw">Password</label><input id="pw" type="password" name="pw">
<select name="month"><option>Jan</option><option>Feb</option></select>
<button type="button" id="next-btn" onclick="document.getElementById('st').textContent='Next pressed'">Next</button>
<button type="submit" data-testid="pay">Pay now</button>
</form><p id="st">Ready</p></body></html>"""


def _browser() -> str | None:
    for p in (os.environ.get("COWORK_VISUAL_BROWSER"), "/opt/pw-browsers/chromium", shutil.which("google-chrome"),
              shutil.which("chromium"), shutil.which("chrome")):
        if p and os.path.exists(p):
            return p
    return None


@pytest.fixture
def portal(monkeypatch):
    pytest.importorskip("playwright")
    exe = _browser()
    if not exe:
        pytest.skip("no Chromium / Chrome on this machine")
    monkeypatch.setenv("COWORK_VISUAL_BROWSER", exe)
    monkeypatch.setenv("COWORK_VISUAL_HEADLESS", "1")

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/"
    from tools import visual_web

    visual_web.shutdown()
    srv.shutdown()


def test_web_visual_run_in_a_real_browser(ctx, portal):
    from core import online

    online.set_settings(ctx.settings)
    ctx.thread_id = "tw"
    ctx.extras["visual"] = {"slow_mo": 0}
    assert "http" in execute_call(ctx, "browser_open", {"url": "file:///etc/passwd"}).summary
    r = execute_call(ctx, "browser_open", {"url": portal})
    assert r.ok, r.summary
    assert r.data["title"] == "Vendor Portal"
    r = execute_call(ctx, "browser_read", {})
    assert r.ok, r.summary
    els = r.data["elements"]
    assert "‹#vendor›" in els and "‹[data-testid=\"pay\"]›" in els and "(password field" in els
    assert "‹select[name=\"month\"]›" in els and "‹#next-btn›" in els
    lines = els.splitlines()
    num = {k: next(i for i, ln in enumerate(lines, 1) if k in ln) for k in ("#vendor", "data-testid", "#pw", "next")}
    # Pay now → Tier 3 (approval first); Next → Tier 2
    assert classify_call(ctx, "c", "browser_click", {"element": num["data-testid"]}).tier == 3
    assert classify_call(ctx, "c", "browser_click", {"element": num["next"]}).tier == 2
    assert classify_call(ctx, "c", "browser_click", {"selector": "#next-btn"}).tier == 2
    assert classify_call(ctx, "c", "browser_click", {"selector": "[data-testid=\"pay\"]"}).tier == 3
    assert "password" in execute_call(ctx, "browser_type", {"element": num["#pw"], "text": "x"}).summary
    r = execute_call(ctx, "browser_type", {"element": num["#vendor"], "text": "Acme"})
    assert r.ok and r.data["locked_args"]["selector"] == "#vendor" and r.data["locked_args"]["text"] == "Acme"
    assert execute_call(ctx, "browser_select", {"selector": "select[name=\"month\"]", "option": "Feb"}).ok
    # highlight-only: outlined, not clicked
    ctx.extras["visual"] = {"slow_mo": 0, "highlight_only": True}
    r = execute_call(ctx, "browser_click", {"selector": "[data-testid=\"pay\"]"})
    assert r.ok and r.data["highlight_only"]
    ctx.extras["visual"] = {"slow_mo": 0}
    assert "Ready" in execute_call(ctx, "browser_read", {}).data["page_text"]
    r = execute_call(ctx, "browser_click", {"selector": "[data-testid=\"pay\"]"})
    assert r.ok and r.data["locked_args"] == {"selector": "[data-testid=\"pay\"]", "label": "Pay now"}
    assert "Paid Acme" in execute_call(ctx, "browser_read", {}).data["page_text"]
    # the glowing ring is on the page
    from tools import visual_web

    key = visual.session_key(ctx)
    assert visual_web.actor().call(lambda a: a.existing(key).evaluate(
        "() => !!document.getElementById('__sd_ring')"))
    # double-Esc: the browser closes and nothing more happens
    visual.abort_all()
    r = execute_call(ctx, "browser_click", {"selector": "#next-btn"})
    assert not r.ok and "Esc" in r.summary
