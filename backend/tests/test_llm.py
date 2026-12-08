import os
import stat
import sys
import time
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from core.errors import ModelNotReady
from core.settings import Settings
from llm import router
from llm.llama_manager import LlamaManager
from llm.mock import MockChatModel
from llm.models import ModelManager, is_gguf

FAKE = Path(__file__).with_name("fake_llama_server.py")


@pytest.fixture
def settings(tmp_path):
    return Settings(tmp_path / "appdata" / "config.json")


def fake_gguf(path: Path, size: int = 1024) -> Path:
    path.write_bytes(b"GGUF" + b"\0" * size)
    return path


@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    script = tmp_path / "llama-server"
    script.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("COWORK_LLAMA_BIN", str(script))
    return script


# ---- text tool-call recovery -------------------------------------------------
NAMES = {"list_dir", "excel_inspect"}


def test_parse_qwen_tool_call_tags():
    m = AIMessage(content='Sure.\n<tool_call>\n{"name": "list_dir", "arguments": {"path": "."}}\n</tool_call>')
    out = router.parse_text_tool_calls(m, NAMES)
    assert out.tool_calls[0]["name"] == "list_dir" and out.tool_calls[0]["args"] == {"path": "."}
    assert out.content == "Sure."


def test_parse_fenced_json_and_bare_json():
    m = AIMessage(content='```json\n{"name": "excel_inspect", "parameters": {"path": "a.xlsx"}}\n```')
    assert router.parse_text_tool_calls(m, NAMES).tool_calls[0]["args"] == {"path": "a.xlsx"}
    m2 = AIMessage(content='{"name": "list_dir", "arguments": "{\\"path\\": \\"x\\"}"}')
    assert router.parse_text_tool_calls(m2, NAMES).tool_calls[0]["args"] == {"path": "x"}


def test_parse_ignores_unknown_tools_and_plain_text():
    m = AIMessage(content='<tool_call>{"name": "rm_rf", "arguments": {}}</tool_call>')
    assert router.parse_text_tool_calls(m, NAMES).tool_calls == []
    plain = AIMessage(content="The total is 42.")
    assert router.parse_text_tool_calls(plain, NAMES) is plain


def test_strip_think():
    assert router.strip_think("<think>hmm</think>\nAnswer") == "Answer"


# ---- routing -------------------------------------------------------------------
def test_endpoint_local_states(settings):
    llama = LlamaManager(settings)
    llama.state = "no_model"
    with pytest.raises(ModelNotReady):
        router.endpoint(settings, llama)
    llama.state = "mock"
    assert isinstance(router.get_chat_model(settings, llama), MockChatModel)
    llama.state, llama.port = "ready", 5555
    ep = router.endpoint(settings, llama)
    assert ep["base_url"] == "http://127.0.0.1:5555/v1" and ep["model"] == "local"


def test_endpoint_cloud(settings):
    llama = LlamaManager(settings)
    settings.update({"llm": {"mode": "cloud", "cloud": {"provider": "anthropic"}}})
    with pytest.raises(ModelNotReady):
        router.endpoint(settings, llama)
    settings.set_api_key("anthropic", "sk-ant-test-1234567890")
    ep = router.endpoint(settings, llama)
    assert ep["base_url"].startswith("https://api.anthropic.com/v1") and ep["api_key"] == "sk-ant-test-1234567890"
    m = router.get_chat_model(settings, llama)
    assert m.model_name == settings.get("llm.cloud.models.anthropic")
    pub = settings.public()
    assert pub["llm"]["cloud"]["keys"]["anthropic"]["has_key"] and "1234567890" not in str(pub)
    assert "secrets" not in pub


def test_settings_guards(settings):
    from core.errors import ValidationFailed

    with pytest.raises(ValidationFailed):
        settings.update({"hitl": {"tier3_requires_approval": False}})
    with pytest.raises(ValidationFailed):
        settings.update({"llm": {"mode": "magic"}})


def test_mock_model_lists_workspace():
    m = MockChatModel(workspaces=["/tmp/x"])
    out = m.invoke([HumanMessage("list my files")])
    assert out.tool_calls[0]["name"] == "list_dir"


# ---- llama manager + real OpenAI client path ---------------------------------
def test_llama_manager_lifecycle_with_fake_server(settings, fake_bin):
    fake_gguf(settings.models_dir() / "tiny-q4_k_m.gguf")
    llama = LlamaManager(settings)
    llama.start()
    try:
        assert llama.state == "ready", llama.error
        assert settings.get("llm.local.model_file") == "tiny-q4_k_m.gguf"
        proc = llama.proc
        # end-to-end through langchain-openai with streaming tool calls
        model = router.get_chat_model(settings, llama)
        schema = {"type": "function", "function": {"name": "list_dir", "description": "list",
                                                   "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}
        out = model.bind_tools([schema]).invoke([HumanMessage("what files do I have?")])
        assert out.tool_calls and out.tool_calls[0]["args"] == {"path": "."}
        res = router.test_connection(settings, llama)
        assert res["ok"] and res["model"] == "local"
    finally:
        llama.stop()
    assert proc.poll() is not None
    assert llama.state == "stopped"


def test_llama_manager_no_binary_is_mock(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("COWORK_LLAMA_BIN", str(tmp_path / "missing"))
    monkeypatch.setenv("PATH", str(tmp_path))
    llama = LlamaManager(settings)
    llama.start()
    assert llama.state == "mock"


def test_llama_manager_no_model(settings, fake_bin):
    llama = LlamaManager(settings)
    llama.start()
    assert llama.state == "no_model"


# ---- model manager -------------------------------------------------------------
def test_model_import_and_list(settings, tmp_path, monkeypatch):
    monkeypatch.setattr("llm.models.MIN_MODEL_BYTES", 10)
    llama = LlamaManager(settings)
    mm = ModelManager(settings, llama)
    src = fake_gguf(tmp_path / "Qwen2.5-3B-Instruct-Q4_K_M.gguf")
    restarted = []
    monkeypatch.setattr(llama, "restart_async", lambda: restarted.append(1))
    info = mm.import_file(str(src))
    assert info["file"] == src.name and info["quant"] == "Q4_K_M" and info["params"] == "3B"
    assert is_gguf(settings.models_dir() / src.name)
    assert settings.get("llm.local.model_file") == src.name and restarted
    ov = mm.overview()
    assert ov["installed"][0]["active"] and len(ov["catalog"]) >= 3


def test_model_import_rejects_non_gguf(settings, tmp_path):
    from core.errors import ValidationFailed

    bad = tmp_path / "x.gguf"
    bad.write_bytes(b"NOPE" * 100)
    with pytest.raises(ValidationFailed):
        ModelManager(settings, LlamaManager(settings)).import_file(str(bad))


def test_model_download_from_local_mirror(settings, tmp_path, monkeypatch):
    """Downloads go through the same code path against a local HTTP 'Hugging Face' mirror."""
    import hashlib
    import threading
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    import functools
    import json

    root = tmp_path / "mirror"
    entry = {"id": "qwen2.5-1.5b", "repo": "Qwen/Qwen2.5-1.5B-Instruct-GGUF", "file": "qwen2.5-1.5b-instruct-q4_k_m.gguf"}
    f = root / entry["repo"] / "resolve" / "main" / entry["file"]
    f.parent.mkdir(parents=True)
    payload = b"GGUF" + os.urandom(300_000)
    f.write_bytes(payload)
    api = root / "api" / "models" / entry["repo"] / "tree" / "main"
    api.parent.mkdir(parents=True)
    api.write_text(json.dumps([{"path": entry["file"], "lfs": {"oid": hashlib.sha256(payload).hexdigest()}}]))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=str(root)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        settings.update({"hf_endpoint": f"http://127.0.0.1:{srv.server_address[1]}"})
        llama = LlamaManager(settings)
        monkeypatch.setattr(llama, "restart_async", lambda: None)
        mm = ModelManager(settings, llama)
        did = mm.start_download("qwen2.5-1.5b")
        for _ in range(100):
            st = mm.download_status(did)
            if st["state"] in ("done", "error"):
                break
            time.sleep(0.05)
        assert st["state"] == "done", st
        assert (settings.models_dir() / entry["file"]).read_bytes() == payload
        assert settings.get("llm.local.model_file") == entry["file"]
    finally:
        srv.shutdown()
