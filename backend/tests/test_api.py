"""HTTP contract tests (SPEC §4/§5)."""
import os

from llm.mock import ScriptedChatModel
from tests.conftest import make_xlsx, parse_sse


def test_auth_required(client):
    from fastapi.testclient import TestClient

    raw = TestClient(client.app)
    assert raw.get("/health").status_code == 200
    r = raw.get("/api/workspaces")
    assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHORIZED"
    assert raw.get("/api/workspaces", headers={"X-Cowork-Token": "wrong"}).status_code == 401
    assert raw.get("/api/workspaces?token=t0k").status_code == 200
    # CORS preflight from the packaged renderer (file:// → Origin: null)
    pre = raw.options("/api/workspaces", headers={"Origin": "null", "Access-Control-Request-Method": "GET",
                                                  "Access-Control-Request-Headers": "x-cowork-token"})
    assert pre.status_code == 200


def test_health_and_info(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["llm"]["mode"] == "local" and h["llm"]["state"] == "mock"
    info = client.get("/api/system/info").json()
    assert info["outlook"]["available"] is False and info["ram_gb"] > 0


def test_onboarding_flow(client, tmp_path):
    st = client.get("/api/onboarding/status").json()
    assert st["completed"] is False and st["steps"]["workspaces"] is True
    det = client.get("/api/onboarding/detect").json()
    assert {"onedrive", "outlook", "models", "suggested_workspaces"} <= det.keys()
    extra = tmp_path / "extra"
    extra.mkdir()
    r = client.post("/api/onboarding/complete", json={"workspaces": [str(extra)], "outlook": "skipped"})
    assert r.json()["completed"]
    assert client.get("/api/onboarding/status").json()["completed"]
    assert len(client.get("/api/workspaces").json()) == 2


def test_workspace_validation(client, tmp_path):
    assert client.post("/api/workspaces", json={"path": "/"}).status_code == 422
    assert client.post("/api/workspaces", json={"path": "/etc"}).status_code == 422
    assert client.post("/api/workspaces", json={"path": str(tmp_path / "missing")}).status_code == 422
    assert client.post("/api/workspaces", json={"path": os.environ["COWORK_DATA_DIR"]}).status_code == 422
    d = tmp_path / "proj"
    d.mkdir()
    ws = client.post("/api/workspaces", json={"path": str(d), "label": "Project"}).json()
    assert ws["label"] == "Project" and ws["kind"] == "local"
    again = client.post("/api/workspaces", json={"path": str(d)}).json()
    assert again["id"] == ws["id"]
    assert client.delete(f"/api/workspaces/{ws['id']}").status_code == 204
    assert client.delete(f"/api/workspaces/{ws['id']}").status_code == 404


def test_tree_and_preview(client, workspace):
    (workspace / "sub").mkdir()
    make_xlsx(workspace / "sub" / "t.xlsx", [["A", "B"], [1, 2]])
    (workspace / ".cowork_history").mkdir()
    ws = client.get("/api/workspaces").json()[0]
    root = client.get(f"/api/workspaces/{ws['id']}/tree", params={"path": ""}).json()
    assert [i["name"] for i in root] == ["sub"]
    sub = client.get(f"/api/workspaces/{ws['id']}/tree", params={"path": "sub"}).json()
    assert sub[0]["rel_path"] == os.path.join("sub", "t.xlsx")
    pv = client.get("/api/files/preview", params={"path": str(workspace / "sub" / "t.xlsx")}).json()
    assert pv["kind"] == "table" and pv["columns"] == ["A", "B"] and pv["rows"] == [[1, 2]]
    bad = client.get("/api/files/preview", params={"path": "/etc/hostname"})
    assert bad.status_code == 403 and bad.json()["error"]["code"] == "SANDBOX_VIOLATION"
    trav = client.get(f"/api/workspaces/{ws['id']}/tree", params={"path": "../.."})
    assert trav.status_code == 403


def test_settings_and_keys(client):
    s = client.patch("/api/settings", json={"llm": {"mode": "cloud", "cloud": {"provider": "openrouter",
                                                                               "models": {"openrouter": "x/y"}}}}).json()
    assert s["llm"]["mode"] == "cloud" and s["llm"]["cloud"]["models"]["openrouter"] == "x/y"
    assert s["llm"]["cloud"]["models"]["openai"]  # deep-merged, not replaced
    assert client.put("/api/settings/api-keys/openrouter", json={"api_key": "sk-or-abcdef123456"}).status_code == 200
    s = client.get("/api/settings").json()
    assert s["llm"]["cloud"]["keys"]["openrouter"] == {"has_key": True, "masked": "sk-…3456"}
    assert "abcdef" not in str(s)
    assert client.patch("/api/settings", json={"hitl": {"tier3_requires_approval": False}}).status_code == 422
    assert client.delete("/api/settings/api-keys/openrouter").status_code == 204
    assert client.get("/api/settings").json()["llm"]["cloud"]["keys"]["openrouter"]["has_key"] is False
    r = client.post("/api/settings/test-llm").json()
    assert r["ok"] is False and "API key" in r["error"]


def test_models_endpoints(client, tmp_path, monkeypatch):
    monkeypatch.setattr("llm.models.MIN_MODEL_BYTES", 10)
    monkeypatch.setattr(client.container.llama, "restart_async", lambda: None)
    ov = client.get("/api/models").json()
    assert ov["installed"] == [] and ov["catalog"][0]["catalog_id"] == "qwen2.5-3b" and ov["catalog"][0]["size_gb"]
    src = tmp_path / "my-model-7b-Q4_K_M.gguf"
    src.write_bytes(b"GGUF" + b"\0" * 64)
    info = client.post("/api/models/import", json={"path": str(src)}).json()
    assert info["file"] == src.name and info["active"]
    assert client.post("/api/models/import", json={"path": str(tmp_path / "nope.gguf")}).status_code == 404
    assert client.post("/api/models/activate", json={"file": "missing.gguf"}).status_code == 404
    assert client.post("/api/models/download", json={"catalog_id": "nope"}).status_code == 404


def test_chat_http_flow_with_approval_and_undo(client, workspace):
    c = client.container
    make_xlsx(workspace / "data.xlsx", [["Vendor", "Amount"], ["Acme", 10], ["Acme", 5], ["Beta", 7]])
    model = ScriptedChatModel(script=[
        [("excel_transform", {"path": "data.xlsx", "ops": [{"op": "groupby", "by": ["Vendor"], "agg": {"Amount": "sum"}}],
                              "output_path": "summary.xlsx"})],
        [("excel_transform", {"path": "data.xlsx", "ops": [], "output_path": "summary.xlsx", "if_exists": "replace"})],
        "Created summary.xlsx with totals per vendor.",
    ], calls=[])
    c.agent.llm_override = lambda: model
    r = client.post("/api/chat/stream", json={"message": "total by vendor", "context_files": [str(workspace / "data.xlsx")]})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    tid = r.headers["x-thread-id"]
    ev = parse_sse(r.text)
    first = next(d for e, d in ev if e == "tool.result")
    assert first["ok"] and first["op_id"] and first["preview"]["kind"] == "table"
    assert (workspace / "summary.xlsx").exists()
    ap = ev[-2][1]
    assert ev[-2][0] == "approval.required" and ap["actions"][0]["risk"] == "overwrite"
    # the attached context file reached the model
    assert "data.xlsx" in model.calls[0][-1].content
    busy = client.post("/api/chat/approve", json={"thread_id": tid, "approval_id": "ap_x", "decision": "approve"})
    assert busy.status_code == 409
    r2 = client.post("/api/chat/approve", json={"thread_id": tid, "approval_id": ap["approval_id"], "decision": "approve"})
    ev2 = parse_sse(r2.text)
    assert ev2[-2] == ("message.final", ev2[-2][1]) and str(workspace / "summary.xlsx") in ev2[-2][1]["outputs"]
    hist = client.get("/api/history").json()
    assert [h["tool"] for h in hist] == ["excel_transform", "excel_transform"]
    assert hist[0]["files"][0]["action"] == "overwritten"
    diff = client.get(f"/api/history/{hist[0]['op_id']}/diff").json()
    assert diff["kind"] == "diff" and diff["before"]["kind"] == "table"
    und = client.post(f"/api/history/{hist[0]['op_id']}/undo").json()
    assert und["restored"] and not und["conflicts"]
    assert client.post(f"/api/history/{hist[0]['op_id']}/undo").status_code == 409
    thread = client.get(f"/api/chat/threads/{tid}").json()
    roles = [m["role"] for m in thread["messages"]]
    assert roles[0] == "user" and "tool" in roles and roles[-1] == "assistant"
    assert client.get("/api/chat/threads").json()[0]["thread_id"] == tid


def test_chat_without_model_gives_clear_error(client):
    client.container.llama.state = "no_model"
    r = client.post("/api/chat/stream", json={"message": "hello"})
    assert r.status_code == 503 and "model" in r.json()["error"]["message"].lower()


def test_cancel_unknown_thread(client):
    assert client.post("/api/chat/cancel", json={"thread_id": "th_none"}).json() == {"cancelled": False}
