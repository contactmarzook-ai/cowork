"""v2.4: Group Policy, signed offline updates, enterprise endpoints (SPEC §35).

The quality test set has its own file, test_v24_quality.py.
"""
from __future__ import annotations

import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

from core import policy, updates
from core.errors import ValidationFailed
from core.policy import POLICIES, PolicyLocked
from core.settings import Settings

ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path, monkeypatch, pol: dict) -> Settings:
    f = tmp_path / "policy.json"
    f.write_text(json.dumps(pol), encoding="utf-8")
    monkeypatch.setenv("COWORK_POLICY_FILE", str(f))
    return Settings(tmp_path / "appdata" / "config.json")


# ---------------------------------------------------------------------------
# Group Policy
# ---------------------------------------------------------------------------
def test_no_policy_changes_nothing(tmp_path):
    s = Settings(tmp_path / "appdata" / "config.json")
    assert not s.policy.active and s.public()["policy"]["active"] is False
    s.update({"llm": {"mode": "cloud"}, "code_runner": {"enabled": True}})
    assert s.get("llm.mode") == "cloud"


def test_policy_parse_mapping_and_problems():
    p = policy.parse({"AllowOnlineMode": 0, "LlmMode": "cloud", "AllowedProviders": "OpenAI, anthropic, foo",
                      "ApprovedFolders": ["C:\\Finance" if sys.platform == "win32" else "/srv/finance", "relative"],
                      "RequireApprovalForEdits": 1, "PrivacyGuardMode": "auto_mask", "AllowCodeRunner": "0",
                      "AllowConnectedFeatures": 0, "AllowParallelHelpers": 0, "WebAllowedDomains": "*.Example.com\nfoo.org",
                      "M365ClientId": " abc ", "GoogleClientSecret": "s3", "UpdateFolder": "\\\\srv\\updates",
                      "UpdatePublicKeys": ["k1"], "AllowUnsignedUpdates": 1, "Bogus": 1, "AllowRemoteMcp": "yes"})
    v = p.values
    assert v["llm.mode"] == "local"  # AllowOnlineMode=0 wins over LlmMode
    assert p.allowed_providers == ["openai", "anthropic"]
    assert len(p.folders) == 1
    assert v["hitl.tier2_requires_approval"] is True and v["pii.mode"] == "auto_mask"
    assert v["code_runner.enabled"] is False and v["helpers.enabled"] is False
    assert v["web.enabled"] is False and v["connectors.m365.enabled"] is False
    assert v["connectors.google.enabled"] is False and v["mcp.allow_remote"] is False
    assert v["web.allowed_domains"] == ["example.com", "foo.org"]
    assert v["connectors.m365.client_id"] == "abc" and v["connectors.google.client_secret"] == "s3"
    assert v["updates.folder"] == "\\\\srv\\updates" and v["updates.public_keys"] == ["k1"]
    assert v["updates.allow_unsigned"] is True
    joined = " ".join(p.problems)
    assert "Bogus" in joined and "foo" in joined and "full paths" in joined and "AllowRemoteMcp" in joined
    pub = p.public()
    assert "GoogleClientSecret" not in pub["values"] and "Bogus" not in pub["values"]


def test_policy_never_turns_online_features_on():
    p = policy.parse({"AllowConnectedFeatures": 1, "AllowCodeRunner": 1, "AllowParallelHelpers": 1, "AllowRemoteMcp": 1})
    assert p.values == {}


def test_policy_locks_settings(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch, {"AllowOnlineMode": 0, "PrivacyGuardMode": "auto_mask",
                                          "AllowConnectedFeatures": 0, "M365ClientId": "org-app"})
    assert s.get("llm.mode") == "local" and s.get("pii.mode") == "auto_mask"
    assert s.get("web.enabled") is False and s.get("connectors.m365.client_id") == "org-app"
    assert s.get("connectors")["m365"]["client_id"] == "org-app"  # parent read sees the locked child
    for patch in ({"llm": {"mode": "cloud"}}, {"web": {"enabled": True}}, {"pii": {"mode": "warn"}},
                  {"connectors": {"m365": {"client_id": "mine"}}}, {"connectors": {"google": {"enabled": True}}}):
        with pytest.raises(PolicyLocked) as e:
            s.update(patch)
        assert e.value.status == 403 and e.value.code == "POLICY_LOCKED"
    # re-sending the locked value, or changing an unlocked one, is fine
    s.update({"llm": {"mode": "local"}, "web": {"timeout_seconds": 9}, "ui": {"theme": "dark"}})
    assert s.get("web.timeout_seconds") == 9
    with pytest.raises(PolicyLocked):
        s.set_api_key("openai", "sk-x")
    pub = s.public()
    assert pub["policy"]["active"] and "llm.mode" in pub["policy"]["locked"]
    assert pub["llm"]["mode"] == "local" and pub["web"]["enabled"] is False
    # the policy is not written into the user's config file
    s.save()
    assert "policy" not in json.loads((tmp_path / "appdata" / "config.json").read_text())


def test_policy_lock_beats_saved_user_value(tmp_path, monkeypatch):
    s = Settings(tmp_path / "appdata" / "config.json")
    s.update({"llm": {"mode": "cloud"}, "helpers": {"enabled": True}})
    s2 = _settings(tmp_path, monkeypatch, {"AllowOnlineMode": 0, "AllowParallelHelpers": 0})
    assert s2.get("llm.mode") == "local" and s2.get("helpers.enabled") is False
    assert s2.data["llm"]["mode"] == "local"


def test_policy_providers(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch, {"AllowedProviders": "anthropic"})
    with pytest.raises(PolicyLocked):
        s.set_api_key("openai", "sk-x")
    with pytest.raises(PolicyLocked):
        s.update({"llm": {"cloud": {"provider": "openai"}}})
    s.update({"llm": {"cloud": {"provider": "anthropic"}}})


def test_policy_folders(tmp_path, monkeypatch):
    fin = tmp_path / "Finance"
    (fin / "q3").mkdir(parents=True)
    other = tmp_path / "Other"
    other.mkdir()
    s = _settings(tmp_path, monkeypatch, {"ApprovedFolders": [str(fin)], "RestrictFoldersToApproved": 1})
    ws = s.workspaces()
    assert ws[0]["path"] == str(fin) and ws[0]["locked"] and ws[0]["kind"] == "policy"
    assert str(fin) in s.workspace_roots()
    with pytest.raises(PolicyLocked):
        s.remove_workspace(ws[0]["id"])
    with pytest.raises(PolicyLocked):
        s.add_workspace(str(other), "Other", "local")
    sub = s.add_workspace(str(fin / "q3"), "Q3", "local")
    assert sub["path"] == str(fin / "q3")
    assert s.add_workspace(str(fin), None, "local")["id"] == ws[0]["id"]  # adding the policy folder again


def test_policy_blocks_remote_mcp(ctx, tmp_path, monkeypatch):
    from core import online
    from tools import mcp_client as mc

    s = _settings(tmp_path, monkeypatch, {"AllowRemoteMcp": 0})
    s.update({"llm": {"mode": "cloud"}})
    online.set_settings(s)
    m = mc.McpManager(tmp_path / "mcp.json", tmp_path / "logs")
    try:
        m.save_config_text(json.dumps({"servers": [{"id": "r", "transport": "http", "url": "https://mcp.example.com/mcp"}]}))
        st = m.servers["r"]
        assert st.state == "offline" and "policy" in st.error
    finally:
        m.shutdown()
        online.set_settings(ctx.settings)


def test_policy_file_unreadable_is_ignored(tmp_path, monkeypatch):
    f = tmp_path / "bad.json"
    f.write_text("{nope", encoding="utf-8")
    monkeypatch.setenv("COWORK_POLICY_FILE", str(f))
    assert not policy.load().active


def test_admx_adml_match_policies():
    admx = (ROOT / "deploy" / "policy" / "StarDesk.admx").read_text(encoding="utf-8")
    adml = (ROOT / "deploy" / "policy" / "en-US" / "StarDesk.adml").read_text(encoding="utf-8")
    import xml.dom.minidom as md

    md.parseString(admx.encode())
    md.parseString(adml.encode())
    names = set(re.findall(r'valueName="([A-Za-z0-9]+)"', admx))
    assert names == set(POLICIES), names ^ set(POLICIES)
    assert admx.count("<policy ") == len(POLICIES)
    for sid in re.findall(r'\$\(string\.([A-Za-z0-9_]+)\)', admx):
        assert f'id="{sid}"' in adml, sid
    for pid in re.findall(r'presentation="\$\(presentation\.([A-Za-z0-9_]+)\)"', admx):
        assert f'<presentation id="{pid}"' in adml, pid
    assert "Software\\Policies\\StarDesk" in admx


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_registry_policy_hkcu(monkeypatch):  # pragma: no cover - windows only
    import winreg

    monkeypatch.delenv("COWORK_POLICY_FILE", raising=False)
    k = winreg.CreateKey(winreg.HKEY_CURRENT_USER, policy.REG_PATH)
    try:
        winreg.SetValueEx(k, "AllowCodeRunner", 0, winreg.REG_DWORD, 0)
        winreg.SetValueEx(k, "WebAllowedDomains", 0, winreg.REG_MULTI_SZ, ["a.com", "b.com"])
        p = policy.load()
        assert p.values["code_runner.enabled"] is False and p.values["web.allowed_domains"] == ["a.com", "b.com"]
        assert (p.source or "").startswith("HKCU\\")
    finally:
        winreg.CloseKey(k)
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, policy.REG_PATH)


# ---------------------------------------------------------------------------
# signed offline updates
# ---------------------------------------------------------------------------
@pytest.fixture
def keys():
    return updates.generate_keypair()


@pytest.fixture
def upd_settings(tmp_path, monkeypatch, keys):
    s = _settings(tmp_path, monkeypatch, {"UpdatePublicKeys": [keys[1]]})
    return s


def _installer(tmp_path, name="StarDesk Setup 2.5.0.exe", body=b"MZ fake installer"):
    p = tmp_path / "build" / name
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(body)
    return p


def test_update_good_package(tmp_path, keys, upd_settings):
    pkg = updates.build_package(_installer(tmp_path), "2.5.0", tmp_path / "u.sdupdate", keys[0], notes="Faster")
    c = updates.check(pkg, upd_settings, "2.4.0")
    pub = c.public()
    assert pub["version"] == "2.5.0" and pub["signed"] and pub["notes"] == "Faster"
    r = updates.import_package(pkg, upd_settings, "2.4.0")
    assert Path(r["path"]).name == "StarDesk-2.5.0.sdupdate"
    lst = updates.listing(upd_settings, "2.4.0")
    assert lst["available"]["version"] == "2.5.0" and not lst["problems"]
    plan = updates.install("2.5.0", upd_settings, "2.4.0", launch=False)
    assert plan["command"][-1] == "/S" and Path(plan["command"][0]).read_bytes() == b"MZ fake installer"
    # once installed, the old package is tidied away
    assert updates.listing(upd_settings, "2.5.0")["imported"] == []
    assert not (updates.store_dir() / "StarDesk-2.5.0.sdupdate").exists()


def _rewrite(src: Path, dst: Path, change) -> Path:
    with zipfile.ZipFile(src) as z:
        items = {n: z.read(n) for n in z.namelist()}
    change(items)
    with zipfile.ZipFile(dst, "w") as z:
        for n, b in items.items():
            z.writestr(n, b)
    return dst


def test_update_rejections(tmp_path, keys, upd_settings):
    good = updates.build_package(_installer(tmp_path), "2.5.0", tmp_path / "g.sdupdate", keys[0])

    def refused(path, current="2.4.0", s=upd_settings):
        with pytest.raises(updates.UpdateRejected) as e:
            updates.check(path, s, current)
        assert e.value.code == "UPDATE_REJECTED"
        return e.value.message

    # tampered installer
    def tamper(items):
        items["StarDesk Setup 2.5.0.exe"] = b"MZ evil"
    assert "checksum" in refused(_rewrite(good, tmp_path / "t.sdupdate", tamper))
    # tampered manifest (signature no longer matches)
    def bump(items):
        m = json.loads(items["manifest.json"])
        m["notes"] = "changed"
        items["manifest.json"] = json.dumps(m).encode()
    assert "trusted key" in refused(_rewrite(good, tmp_path / "m.sdupdate", bump))
    # signed with a different key
    other = updates.generate_keypair()[0]
    wrong = updates.build_package(_installer(tmp_path), "2.5.0", tmp_path / "w.sdupdate", other)
    assert "trusted key" in refused(wrong)
    # unsigned
    unsigned = updates.build_package(_installer(tmp_path), "2.5.0", tmp_path / "n.sdupdate", None)
    assert "not signed" in refused(unsigned)
    # not newer / min_version
    assert "not newer" in refused(good, current="2.5.0")
    needs = updates.build_package(_installer(tmp_path), "2.6.0", tmp_path / "mv.sdupdate", keys[0], min_version="2.5.0")
    assert "2.5.0 or later" in refused(needs)
    # path tricks and extra files
    def extra(items):
        items["../evil.dll"] = b"x"
    assert "Unexpected file" in refused(_rewrite(good, tmp_path / "x.sdupdate", extra))
    # not a zip / not ours
    junk = tmp_path / "junk.sdupdate"
    junk.write_bytes(b"hello")
    assert "not a zip" in refused(junk)
    def other_product(items):
        m = json.loads(items["manifest.json"])
        m["product"] = "Something"
        items["manifest.json"] = json.dumps(m).encode()
        del items["manifest.sig"]
    assert "not for Star Desk" in refused(_rewrite(good, tmp_path / "p.sdupdate", other_product))
    assert "No such file" in refused(tmp_path / "missing.sdupdate")
    with pytest.raises(ValidationFailed):
        updates.build_package(tmp_path / "x.txt", "1.0.0", tmp_path / "bad.sdupdate", None)


def test_unsigned_allowed_only_by_policy(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch, {"AllowUnsignedUpdates": 1})
    pkg = updates.build_package(_installer(tmp_path, "StarDesk-2.5.0.msi"), "2.5.0", tmp_path / "u.sdupdate", None)
    c = updates.check(pkg, s, "2.4.0")
    assert c.public()["signed"] is False
    assert updates.install_command(Path("C:/x/StarDesk-2.5.0.msi"))[:2] == ["msiexec", "/i"]
    # the user cannot switch unsigned updates on themselves
    with pytest.raises(PolicyLocked):
        s.update({"updates": {"allow_unsigned": False}})


def test_update_folder_scan(tmp_path, monkeypatch, keys):
    share = tmp_path / "share"
    share.mkdir()
    s = _settings(tmp_path, monkeypatch, {"UpdatePublicKeys": [keys[1]], "UpdateFolder": str(share)})
    updates.build_package(_installer(tmp_path), "2.5.0", share / "StarDesk-2.5.0.sdupdate", keys[0])
    updates.build_package(_installer(tmp_path), "2.3.0", share / "StarDesk-2.3.0.sdupdate", keys[0])  # older: skipped
    (share / "broken.sdupdate").write_bytes(b"nope")
    lst = updates.listing(s, "2.4.0")
    assert [o["version"] for o in lst["offered"]] == ["2.5.0"] and lst["available"]["version"] == "2.5.0"
    assert len(lst["problems"]) == 1 and "broken" in lst["problems"][0]["path"]
    plan = updates.install("2.5.0", s, "2.4.0", launch=False)  # imported from the share on demand
    assert plan["version"] == "2.5.0" and (updates.store_dir() / "StarDesk-2.5.0.sdupdate").exists()


def test_version_parse():
    assert updates.parse_version("2.10.0") > updates.parse_version("2.9.9")
    with pytest.raises(ValidationFailed):
        updates.parse_version("two")


def test_make_update_package_script(tmp_path, keys):
    import subprocess

    exe = _installer(tmp_path)
    prefix = tmp_path / "keys" / "it"
    py = sys.executable
    script = str(ROOT / "scripts" / "make_update_package.py")
    subprocess.run([py, script, "--keygen", str(prefix)], check=True, capture_output=True)
    out = tmp_path / "out.sdupdate"
    subprocess.run([py, script, "--installer", str(exe), "--version", "2.5.0", "--key", f"{prefix}.pem",
                    "--notes", "x", "--out", str(out)], check=True, capture_output=True, cwd=ROOT / "backend")
    pub = Path(f"{prefix}.pub").read_text().strip()

    class S:
        def get(self, k, d=None):
            return {"updates.public_keys": [pub]}.get(k, d)
    assert updates.check(out, S(), "2.4.0").public()["signed"]


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
def test_api_policy_and_locked_patch(tmp_path, monkeypatch, workspace):
    from fastapi.testclient import TestClient

    from api.app import Container, create_app

    f = tmp_path / "policy.json"
    f.write_text(json.dumps({"AllowOnlineMode": 0, "AllowCodeRunner": 0}), encoding="utf-8")
    monkeypatch.setenv("COWORK_POLICY_FILE", str(f))
    c = Container(data=tmp_path / "appdata", start_llama=False)
    with TestClient(create_app(c, token="t"), headers={"X-Cowork-Token": "t"}) as tc:
        r = tc.get("/api/policy").json()
        assert r["active"] and "llm.mode" in r["locked"]
        r = tc.patch("/api/settings", json={"llm": {"mode": "cloud"}})
        assert r.status_code == 403 and r.json()["error"]["code"] == "POLICY_LOCKED"
        assert tc.get("/api/settings").json()["policy"]["locked"] == ["code_runner.enabled", "code_runner.online_help", "llm.mode"]
        assert tc.put("/api/settings/api-keys/openai", json={"api_key": "sk"}).status_code == 403


def test_api_updates(client, tmp_path, keys, monkeypatch):
    c = client.container
    monkeypatch.setattr(c.settings.policy, "values", {"updates.public_keys": [keys[1]]})
    pkg = updates.build_package(_installer(tmp_path), "9.0.0", tmp_path / "u.sdupdate", keys[0])
    assert client.get("/api/updates").json()["available"] is None
    r = client.post("/api/updates/import", json={"path": str(pkg)})
    assert r.status_code == 200 and r.json()["version"] == "9.0.0"
    assert client.get("/api/updates").json()["available"]["version"] == "9.0.0"
    junk = tmp_path / "j.sdupdate"
    junk.write_bytes(b"x")
    r = client.post("/api/updates/import", json={"path": str(junk)})
    assert r.status_code == 422 and r.json()["error"]["code"] == "UPDATE_REJECTED"
    rows = c.agent.audit.query(limit=10) if hasattr(c.agent.audit, "query") else None
    if rows is not None:
        assert any("update" in (x.get("tool") or "") for x in (rows.get("items") if isinstance(rows, dict) else rows))
    if sys.platform != "win32":
        assert client.post("/api/updates/9.0.0/install").status_code == 409


def test_api_quality_and_recommendation(client):
    import time

    from llm.mock import ScriptedChatModel

    c = client.container
    m = ScriptedChatModel(script=[], calls=[])
    c.agent.llm_override = lambda: m
    st = client.get("/api/quality/status").json()
    assert st["running"] is False and st["tasks"] >= 50 and st["last"] is None
    assert client.get("/api/quality/report").status_code == 404
    assert client.post("/api/quality/run", json={"tasks": ["nope"]}).status_code == 422
    r = client.post("/api/quality/run", json={"tasks": ["xl-clean", "fs-count"]})
    assert r.status_code == 202
    for _ in range(300):
        st = client.get("/api/quality/status").json()
        if not st["running"]:
            break
        time.sleep(0.1)
    assert st["error"] is None and st["last"]["ran"] == 2 and st["last"]["created"]
    assert all("tasks" in v for v in st["last"]["categories"].values())
    rep = client.get("/api/quality/report").json()
    assert len(rep["results"]) == 2
    assert "Star Desk quality report" in client.get("/api/quality/report?format=html").text
    rec = client.get("/api/models/recommendation").json()
    assert rec["ram_gb"] > 0 and rec["model"]["id"]
