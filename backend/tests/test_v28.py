"""v2.8 (SPEC §39): the 🌐 Web toggle per message and Short / Normal / Deep dive answers."""

import httpx
import pytest
from langchain_core.messages import SystemMessage

from core import online
from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse
from tools import web


@pytest.fixture
def web_on(container, workspace):
    s = container.settings
    s.update({"web": {"enabled": True, "local_mode": True, "allowed_domains": ["intranet.acme.local"],
                      "respect_robots": False, "min_interval_ms": 0}})
    online.set_settings(s)
    hits = []

    def site(req):
        hits.append(str(req.url))
        return httpx.Response(200, text="<html><title>Leave</title><body><p>24 days of leave</p></body></html>",
                              headers={"content-type": "text/html"})

    web.TRANSPORT = httpx.MockTransport(site)
    yield hits
    web.TRANSPORT = None
    online.set_settings(None)


def script(container, *items):
    m = ScriptedChatModel(script=list(items), calls=[], bound=[])
    container.agent.llm_override = lambda: m
    return m


def run(container, msg, **kw):
    a = container.agent
    t = a.create_thread()["thread_id"]
    return t, parse_sse("".join(a.stream_chat(t, msg, **kw)))


def system_of(model) -> str:
    return next(m.content for m in model.calls[0] if isinstance(m, SystemMessage))


def test_web_toggle_off_hides_and_blocks_web_tools(container, web_on):
    m = script(container, [("web_fetch", {"url": "https://intranet.acme.local/hr"})], "Done.")
    _, ev = run(container, "read the leave page on the intranet web site", web=False)
    assert not any(n.startswith("web_") for n in m.bound[0])
    res = next(d for e, d in ev if e == "tool.result")
    assert not res["ok"] and "Web search is off" in res["summary"]
    assert web_on == []  # nothing left the PC


def test_web_toggle_on_offers_web_tools(container, web_on):
    m = script(container, [("web_fetch", {"url": "https://intranet.acme.local/hr"})], "24 days.")
    _, ev = run(container, "read the leave page on the intranet web site", web=True)
    assert "web_fetch" in m.bound[0]
    assert next(d for e, d in ev if e == "tool.result")["ok"] and web_on


def test_web_off_in_cloud_mode_removes_web_from_all_tools(container, web_on):
    container.settings.update({"llm": {"mode": "cloud"}})
    m = script(container, "ok")
    run(container, "hello", web=False)
    assert m.bound[0] and not any(n.startswith("web_") for n in m.bound[0])
    m = script(container, "ok")
    run(container, "hello", web=True)
    assert "web_fetch" in m.bound[0]


def test_web_off_survives_an_approval_resume(container, web_on, workspace):
    (workspace / "a.txt").write_text("x")
    m = script(container, [("write_text_file", {"path": "b.txt", "content": "y"})],
               [("web_fetch", {"url": "https://intranet.acme.local/hr"})], "Done.")
    container.settings.update({"hitl": {"tier2_requires_approval": True}})
    t, ev = run(container, "write b.txt then check the intranet web site", web=False)
    ap = next((d for e, d in ev if e == "approval.required"), None)
    if ap:
        ev = parse_sse("".join(container.agent.stream_approve(t, ap["approval_id"], "approve")))
    res = [d for e, d in ev if e == "tool.result"]
    assert any("Web search is off" in r["summary"] for r in res) and web_on == []
    assert all(not any(n.startswith("web_") for n in b) for b in m.bound)


def test_answer_styles_change_the_prompt(container):
    from agent.prompts import STYLE_BLOCKS

    for style, needle in (("short", "Answer length: SHORT"), ("deep", "Answer length: DEEP DIVE")):
        m = script(container, "ok")
        run(container, "explain the leave policy", answer_style=style)
        assert needle in system_of(m)
    m = script(container, "ok")
    run(container, "explain the leave policy")
    assert "Answer length" not in system_of(m) and STYLE_BLOCKS["normal"] == ""
    with pytest.raises(Exception, match="answer_style"):
        run(container, "x", answer_style="huge")


def test_deep_dive_model_settings(container):
    from llm import router

    assert router.max_tokens("local", "deep") == 4096 and router.max_tokens("local") == 2048
    assert router.max_tokens("openai", "deep") == 8192 and router.max_tokens("openai", "short") == 4096
    s = container.settings
    s.update({"llm": {"temperature": 0.4}})
    assert router._temperature(s, "deep") == 0.1 and router._temperature(s, None) == 0.4


def test_api_passes_options(container, workspace):
    from fastapi.testclient import TestClient

    from api.app import create_app

    seen = {}
    real = container.agent.stream_chat

    def spy(tid, message, *a, **kw):
        seen.update(kw)
        return real(tid, message, *a, **kw)

    container.agent.stream_chat = spy
    script(container, "ok")
    with TestClient(create_app(container, token="t"), headers={"X-Cowork-Token": "t"}) as tc:
        r = tc.post("/api/chat/stream", json={"message": "hi", "web": False, "answer_style": "deep"})
        assert r.status_code == 200 and seen["web"] is False and seen["answer_style"] == "deep"
        r = tc.post("/api/chat/stream", json={"message": "hi", "answer_style": "long"})
        assert r.status_code in (400, 422)


def test_teams_request_options():
    from core.teams_chat import request_options

    assert request_options("web deep: latest SEBI circulars") == ("latest SEBI circulars", True, "deep")
    assert request_options("short: total of Q3") == ("total of Q3", False, "short")
    assert request_options("Web, Short: x") == ("x", True, "short")
    assert request_options("summarise the tracker") == ("summarise the tracker", False, None)
    assert request_options("website: list") == ("website: list", False, None)
