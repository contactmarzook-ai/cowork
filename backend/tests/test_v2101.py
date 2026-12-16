"""v2.10.1 hardening (SPEC §42.7): Visual settings / policy, typed text → flow inputs, no unattended visual runs,
forget portal sign-ins."""
from __future__ import annotations

import json

import pytest

from core import visual
from core.errors import ValidationFailed
from core.flows import normalize, parameterize_text
from core.policy import PolicyLocked
from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse
from tools import desktop, visual_desktop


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


def consume(gen):
    return [e for chunk in gen for e in parse_sse(chunk)]


def _app():
    return visual_desktop.runner().provider.app


# ---------------------------------------------------------------------------
# Group Policy: AllowVisualMode
# ---------------------------------------------------------------------------
def test_allow_visual_mode_policy(tmp_path, monkeypatch):
    from core.settings import Settings

    pol = tmp_path / "p.json"
    pol.write_text(json.dumps({"AllowVisualMode": 0}))
    monkeypatch.setenv("COWORK_POLICY_FILE", str(pol))
    s = Settings(tmp_path / "c.json")
    assert s.get("visual.enabled") is False
    with pytest.raises(PolicyLocked):
        s.update({"visual": {"enabled": True}})
    s.update({"visual": {"slow_mo": 500}})  # the rest of the section stays editable
    pol.write_text(json.dumps({"AllowVisualMode": 1}))
    assert Settings(tmp_path / "c2.json").get("visual.enabled") is True  # 1 = users may use it (not forced)


def test_admx_lists_allow_visual_mode():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "deploy" / "policy"
    admx = (root / "StarDesk.admx").read_text(encoding="utf-8")
    adml = (root / "en-US" / "StarDesk.adml").read_text(encoding="utf-8")
    assert 'valueName="AllowVisualMode"' in admx and 'SUPPORTED_StarDesk2101' in admx
    assert 'id="AllowVisualMode_Help"' in adml and 'id="SUPPORTED_StarDesk2101"' in adml


# ---------------------------------------------------------------------------
# Visual off: tools, flows, chat
# ---------------------------------------------------------------------------
def test_visual_off_blocks_tools_and_flows(client):
    c = client.container
    c.settings.update({"desktop": {"enabled": True}})
    f = c.flows.save({"name": "V", "mode": "visual", "steps": [
        {"tool": "app_click", "args": {"window": "Demo Ledger", "automation_id": "clear"}}]})
    c.settings.update({"visual": {"enabled": False}})
    from tools.base import available_specs

    assert not any(s.group in visual.GROUPS for s in available_specs(None))
    r = client.post(f"/api/flows/{f['id']}/run", json={})
    assert r.status_code in (400, 422) and "Visual mode is turned off" in r.text
    r = client.post(f"/api/flows/{f['id']}/run", json={"highlight_only": True})
    assert r.status_code in (400, 422)
    c.settings.update({"visual": {"enabled": True}})
    assert client.post(f"/api/flows/{f['id']}/run", json={}).status_code == 200


def test_visual_chat_refused_when_setting_off(container):
    c = container
    c.settings.update({"desktop": {"enabled": True}, "visual": {"enabled": False},
                       "hitl": {"tier2_requires_approval": False}})
    model = ScriptedChatModel(script=[[("app_list_windows", {})], "ok"], calls=[])
    c.agent.llm_override = lambda: model
    tid = c.agent.create_thread()["thread_id"]
    ev = consume(c.agent.stream_chat(tid, "list windows", visual_mode=True))
    res = [d for e, d in ev if e == "tool.result"]
    assert res and not res[0]["ok"]


# ---------------------------------------------------------------------------
# never unattended
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("source", ["schedule", "hot_folder", "email_trigger", "teams_chat"])
def test_no_visual_tools_from_unattended_sources(container, source):
    c = container
    c.settings.update({"desktop": {"enabled": True}, "hitl": {"tier2_requires_approval": False}})
    model = ScriptedChatModel(script=[[("app_click", {"window": "Demo Ledger", "automation_id": "clear"})], "ok"],
                              calls=[])
    c.agent.llm_override = lambda: model
    tid = c.agent.create_thread()["thread_id"]
    _app().vals["vendor"] = "Keep"
    ev = consume(c.agent.stream_chat(tid, "clear the ledger", source=source, auto_tier2=True, visual_mode=True))
    res = [d for e, d in ev if e == "tool.result"]
    assert res and not res[0]["ok"] and "Visual mode is off" in res[0]["summary"]
    assert _app().vals["vendor"] == "Keep"  # nothing was clicked


def test_visual_flow_only_runs_when_started_by_the_user(container):
    c = container
    c.settings.update({"desktop": {"enabled": True}})
    vf = c.flows.save({"name": "V", "mode": "visual", "steps": [
        {"tool": "app_click", "args": {"window": "Demo Ledger", "automation_id": "clear"}}]})
    bf = c.flows.save({"name": "B", "steps": [{"tool": "list_dir", "args": {"path": "."}}]})
    for src in ("schedule", "hot_folder", "email_trigger", "teams_chat"):
        with pytest.raises(ValidationFailed, match="only run when started by you"):
            c.flow_runner.stream(vf["id"], source=src)
        _rid, gen = c.flow_runner.stream(bf["id"], source=src)  # background flows are unaffected
        assert any(e == "run.completed" for e, _ in consume(gen))
    _rid, gen = c.flow_runner.stream(vf["id"], dry_run=True, source="schedule")  # a check changes nothing
    assert any(e == "run.completed" for e, _ in consume(gen))
    _rid, gen = c.flow_runner.stream(vf["id"])
    assert [d for e, d in consume(gen) if e == "run.completed"][-1]["ok"]


# ---------------------------------------------------------------------------
# typed text → flow inputs
# ---------------------------------------------------------------------------
def test_parameterize_text_names_inputs_after_fields():
    steps = [{"id": "s1", "tool": "browser_type", "args": {"selector": "#vendor", "label": "Vendor name",
                                                           "text": "Acme"}},
             {"id": "s2", "tool": "app_type", "args": {"window": "W", "automation_id": "amount", "label": "Amount",
                                                       "text": "4,500"}},
             {"id": "s3", "tool": "app_type", "args": {"window": "W", "automation_id": "x", "label": "Vendor name",
                                                       "text": "Second"}},
             {"id": "s4", "tool": "browser_type", "args": {"selector": "#q", "label": "123 search", "text": "x"}},
             {"id": "s5", "tool": "browser_type", "args": {"selector": "#z", "text": "{{input.folder}}"}},
             {"id": "s6", "tool": "browser_click", "args": {"selector": "#go", "text": "not typed"}}]
    inputs, out = parameterize_text(steps, [{"name": "folder", "type": "path", "default": "C:/x", "label": "Folder"}])
    assert [i["name"] for i in inputs] == ["folder", "vendor_name", "amount", "vendor_name_2", "f_123_search"]
    assert [i["default"] for i in inputs[1:]] == ["Acme", "4,500", "Second", "x"]
    assert inputs[1]["label"] == "Vendor name" and inputs[1]["type"] == "text"
    assert [s["args"]["text"] for s in out] == ["{{input.vendor_name}}", "{{input.amount}}", "{{input.vendor_name_2}}",
                                                "{{input.f_123_search}}", "{{input.folder}}", "not typed"]
    normalize({"name": "ok", "mode": "visual", "inputs": inputs, "steps": out})  # valid flow


def test_saved_visual_flow_takes_new_typed_values(client):
    c = client.container
    c.settings.update({"desktop": {"enabled": True}, "hitl": {"tier2_requires_approval": False}})
    model = ScriptedChatModel(script=[
        [("app_type", {"window": "Demo Ledger", "automation_id": "vendor", "text": "Acme Traders"})],
        [("app_type", {"window": "Demo Ledger", "automation_id": "amount", "text": "12,000"})],
        [("app_click", {"window": "Demo Ledger", "automation_id": "save"})], "Saved."], calls=[])
    c.agent.llm_override = lambda: model
    tid = c.agent.create_thread()["thread_id"]
    consume(c.agent.stream_chat(tid, "add an invoice", visual_mode=True))
    flow = client.post(f"/api/flows/from-thread/{tid}", json={"name": "Invoice"}).json()
    assert {i["name"]: i["default"] for i in flow["inputs"]} == {"vendor": "Acme Traders", "amount": "12,000"}
    ev = parse_sse(client.post(f"/api/flows/{flow['id']}/run",
                               json={"inputs": {"vendor": "Bharat Supplies", "amount": "900"}}).text)
    assert ev[-1][1]["ok"] and ev[-1][1]["llm_calls"] == 0
    assert _app().rows[-1].endswith("Bharat Supplies  900")
    # background flows from a chat keep typed arguments as they were
    bg = client.post(f"/api/flows/from-thread/{tid}", json={"name": "Invoice bg", "mode": "background"}).json()
    assert bg["inputs"] == [] and bg["steps"][0]["args"]["text"] == "Acme Traders"


# ---------------------------------------------------------------------------
# forget portal sign-ins
# ---------------------------------------------------------------------------
def test_forget_signins(client):
    from core.paths import data_dir

    prof = data_dir() / "visual" / "browser-profile"
    (prof / "Default").mkdir(parents=True)
    (prof / "Default" / "Cookies").write_text("x")
    visual.begin("thread:busy", "web")
    r = client.post("/api/visual/forget-signins", json={})
    assert r.status_code == 409 and prof.exists()  # not while a visual run is going
    visual.release("thread:busy")
    assert client.post("/api/visual/forget-signins", json={}).json() == {"ok": True}
    assert not prof.exists()
