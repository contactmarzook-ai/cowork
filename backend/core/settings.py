"""Persistent JSON configuration (SPEC §4.4)."""
from __future__ import annotations

import copy
import re
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any

from core.errors import ValidationFailed
from core.paths import data_dir, default_models_dir
from security import secrets

PROVIDERS = ("openai", "anthropic", "openrouter")

# llama-server flags for 8 GB laptops (SPEC §41.4)
SPEED_ARGS = ("-fa", "-ctk", "q8_0", "-ctv", "q8_0")

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 1,
    "onboarding_completed": False,
    "outlook_choice": "pending",
    "workspaces": [],
    "llm": {
        "mode": "local",
        # v2.9 8 GB speed defaults: flash attention + 8-bit KV cache (about half the KV memory of f16, with no
        # visible quality loss). llama_manager adapts them to the llama-server build (e.g. `-fa on`).
        "local": {"model_file": None, "ctx_size": 16384, "threads": 0, "gpu_layers": 0,
                  "extra_args": list(SPEED_ARGS), "extra_args_rev": 2, "idle_unload_minutes": 5},
        "cloud": {
            "provider": "openai",
            "models": {
                "openai": "gpt-4.1-mini",
                "anthropic": "claude-sonnet-5-5",
                "openrouter": "qwen/qwen-2.5-72b-instruct",
            },
            "base_urls": {
                "openai": "https://api.openai.com/v1",
                "anthropic": "https://api.anthropic.com/v1/",
                "openrouter": "https://openrouter.ai/api/v1",
            },
        },
        "temperature": 0.2,
        "max_tool_iterations": 15,
        "tool_schema_budget_tokens": 3600,
    },
    "hitl": {"tier2_requires_approval": False, "tier3_requires_approval": True},
    "models_dir": None,
    "outlook": {"enabled": True},
    "ocr": {"min_chars_per_page": 25, "dpi": 250},
    "secrets": {},
    "telemetry": False,
    "scheduler": {"paused": False},
    # v1.6 (SPEC §21)
    "rag": {"workspaces": [], "embedder": "auto"},
    "batch": {"max_chars_per_file": 6000},
    # cloud-mode sensitive data guard (SPEC §22.1): warn | auto_mask | off
    "pii": {"mode": "warn", "contacts": True, "allowed_email_domains": []},
    # offline speech-to-text (SPEC §22.2): installed Whisper model folder name under <models>/whisper
    "audio": {"whisper_model": None},
    # v1.9 audit log retention (SPEC §24.1)
    "audit": {"retention_days": 90},
    # live meeting recorder (SPEC §26): safety stop, keep/delete raw audio, workspace for the minutes
    "meetings": {"max_minutes": 240, "delete_audio_after": False, "minutes_workspace_id": None},
    # v2.0 plan → do → check (SPEC §31): plan_mode auto|always|off, preview_plan risky|always|off,
    # escalate_to_cloud: retry a failed step on the online model (local mode with a cloud key; off by default)
    "agent": {"plan_mode": "auto", "preview_plan": "risky", "escalate_to_cloud": False},
    # v2.1 sandboxed code runner (SPEC §32.1): run_python limits; mcp_memory_mb caps each MCP server (Windows)
    # v2.7 online_help: off | ask | auto — better code from the online model's API (SPEC §38.2)
    "code_runner": {"enabled": True, "timeout_seconds": 120, "memory_mb": 2048, "online_help": "off",
                    "online_model": "", "share_samples": False},
    "isolation": {"mcp_memory_mb": 2048},
    # v2.2 (SPEC §33): dictation language ("" = detect); first-run sample workspace state
    "dictation": {"language": ""},
    "first_run": {"sample_path": None, "dismissed": False},
    # v2.3 (SPEC §34): connected features — all off by default and online mode only
    "web": {"enabled": False, "allowed_domains": [], "search_url": "", "max_kb": 2048,
            # v2.7 (SPEC §38.1)
            "local_mode": False, "presets": [], "respect_robots": True, "min_interval_ms": 1000,
            "search_provider": "template", "google_cx": ""},
    "connectors": {"m365": {"enabled": False, "client_id": "", "tenant": "organizations"},
                   "google": {"enabled": False, "client_id": "", "client_secret": ""}},
    "helpers": {"enabled": False, "max_parallel": 4, "local_slots": 0},
    # v2.5 team reporting (SPEC §36): off by default; the webhook URL is a DPAPI secret (or set by policy)
    "team_report": {"enabled": False, "label": "", "hide_file_names": False, "approval_wait_minutes": 30,
                    "sources": {"schedule": True, "hot_folder": True, "email_trigger": True, "flow": True,
                                "skill": True}},
    # v2.7 drive desktop apps (SPEC §38.3) and chat from Teams (SPEC §38.4): off by default
    "desktop": {"enabled": False, "trusted_apps": [], "blocked_apps": []},
    "teams_chat": {"enabled": False, "chat_id": "", "chat_label": "", "poll_seconds": 15, "prefix": "",
                   "allow_approvals": True, "mask_identifiers": True, "max_reply_chars": 3000},
    # v2.10 visual flows (SPEC §42): the chat box's Visual toggle and Visual flows; desktop apps also need "desktop"
    "visual": {"enabled": True, "slow_mo": 250, "browser_path": ""},
    "brand": {"word_template_path": None, "ppt_template_path": None, "logo_path": None, "email_signature": None},
}


_DOMAIN_RE = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9-]{0,62})(\.[a-z0-9]([a-z0-9-]{0,62}))*$")


def _check_team_report(patch: dict) -> None:
    """Validate team reporting settings (SPEC §36). The webhook URL is saved through its own endpoint only."""
    tr = patch.get("team_report")
    if not isinstance(tr, dict):
        return
    if "webhook_url" in tr:
        raise ValidationFailed("Save the Teams webhook with PUT /api/team-report/webhook")
    if "label" in tr and (not isinstance(tr["label"], str) or len(tr["label"]) > 60):
        raise ValidationFailed("team_report.label must be text of at most 60 characters")
    if "approval_wait_minutes" in tr:
        v = tr["approval_wait_minutes"]
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 1440:
            raise ValidationFailed("team_report.approval_wait_minutes must be a whole number from 0 to 1440")
    src = tr.get("sources")
    if src is not None:
        from core.team_report import SOURCES

        if not isinstance(src, dict) or any(k not in SOURCES or not isinstance(v, bool) for k, v in src.items()):
            raise ValidationFailed("team_report.sources: " + ", ".join(SOURCES) + " → true/false")


_EXE_RE = re.compile(r"^[A-Za-z0-9 _.\-]{1,80}$")


def _check_v27(patch: dict) -> None:
    """Desktop control and Teams chat settings (SPEC §38.3, §38.4)."""
    dk = patch.get("desktop")
    if isinstance(dk, dict):
        if "enabled" in dk and not isinstance(dk["enabled"], bool):
            raise ValidationFailed("desktop.enabled must be true or false")
        for key in ("trusted_apps", "blocked_apps"):
            if key in dk:
                v = dk[key]
                if not isinstance(v, list) or len(v) > 100 or any(not isinstance(x, str) or not _EXE_RE.match(x.strip())
                                                                  for x in v):
                    raise ValidationFailed(f"desktop.{key} must be a list of program names like EXCEL.EXE")
                dk[key] = sorted({x.strip().lower() if x.strip().lower().endswith(".exe") else x.strip().lower() + ".exe"
                                  for x in v})
    vs = patch.get("visual")
    if isinstance(vs, dict):
        if "enabled" in vs and not isinstance(vs["enabled"], bool):
            raise ValidationFailed("visual.enabled must be true or false")
        if "slow_mo" in vs and not (isinstance(vs["slow_mo"], int) and not isinstance(vs["slow_mo"], bool)
                                    and 0 <= vs["slow_mo"] <= 2000):
            raise ValidationFailed("visual.slow_mo must be a whole number of milliseconds from 0 to 2000")
        if "browser_path" in vs and (not isinstance(vs["browser_path"], str) or len(vs["browser_path"]) > 400):
            raise ValidationFailed("visual.browser_path must be the path of msedge.exe or chrome.exe (or empty)")
    tc = patch.get("teams_chat")
    if isinstance(tc, dict):
        for key in ("enabled", "allow_approvals", "mask_identifiers"):
            if key in tc and not isinstance(tc[key], bool):
                raise ValidationFailed(f"teams_chat.{key} must be true or false")
        for key, lo, hi in (("poll_seconds", 10, 300), ("max_reply_chars", 300, 20000)):
            if key in tc and not (isinstance(tc[key], int) and not isinstance(tc[key], bool) and lo <= tc[key] <= hi):
                raise ValidationFailed(f"teams_chat.{key} must be a whole number from {lo} to {hi}")
        for key, n in (("chat_id", 300), ("chat_label", 120), ("prefix", 30)):
            if key in tc and (not isinstance(tc[key], str) or len(tc[key]) > n):
                raise ValidationFailed(f"teams_chat.{key} must be text of at most {n} characters")
        if "prefix" in tc:
            tc["prefix"] = tc["prefix"].strip().lower()


def _check_connected(patch: dict) -> None:
    """Validate the v2.3 connected-feature settings (SPEC §34)."""
    web = patch.get("web")
    if isinstance(web, dict):
        if "allowed_domains" in web:
            doms = web["allowed_domains"]
            if not isinstance(doms, list) or len(doms) > 200:
                raise ValidationFailed("web.allowed_domains must be a list (at most 200)")
            clean = []
            for d in doms:
                d = str(d).strip().lower().rstrip(".")
                if d.startswith(("http://", "https://")):
                    d = d.split("://", 1)[1].split("/", 1)[0]
                d = d.split(":", 1)[0]
                if not d:
                    continue
                if not _DOMAIN_RE.match(d):
                    raise ValidationFailed(f"'{d}' is not a domain name")
                clean.append(d[2:] if d.startswith("*.") else d)
            web["allowed_domains"] = sorted(set(clean))
        url = web.get("search_url")
        if url and (not str(url).lower().startswith(("http://", "https://")) or "{q}" not in str(url)):
            raise ValidationFailed("web.search_url must start with http(s):// and contain {q}")
        if "presets" in web:
            from tools.web import PRESETS

            pr = web["presets"]
            if not isinstance(pr, list) or any(x not in PRESETS for x in pr):
                raise ValidationFailed("web.presets: " + ", ".join(PRESETS))
            web["presets"] = sorted(set(pr))
        for key in ("local_mode", "respect_robots"):
            if key in web and not isinstance(web[key], bool):
                raise ValidationFailed(f"web.{key} must be true or false")
        if "min_interval_ms" in web:
            mi = web["min_interval_ms"]
            if not (isinstance(mi, int) and not isinstance(mi, bool) and 0 <= mi <= 10000):
                raise ValidationFailed("web.min_interval_ms must be a whole number from 0 to 10000")
        if web.get("search_provider") not in (None, "template", "google", "brave"):
            raise ValidationFailed("web.search_provider must be 'template', 'google' or 'brave'")
        cx = web.get("google_cx")
        if cx is not None and (not isinstance(cx, str) or len(cx) > 100 or any(ch.isspace() for ch in cx)):
            raise ValidationFailed("web.google_cx must be text without spaces")
        if "max_kb" in web:
            mk = web["max_kb"]
            if not (isinstance(mk, int) and not isinstance(mk, bool) and 64 <= mk <= 20480):
                raise ValidationFailed("web.max_kb must be a whole number from 64 to 20480")
    hp = patch.get("helpers")
    if isinstance(hp, dict):
        for key, lo, hi in (("max_parallel", 1, 8), ("local_slots", 0, 4)):
            if key in hp and not (isinstance(hp[key], int) and not isinstance(hp[key], bool) and lo <= hp[key] <= hi):
                raise ValidationFailed(f"helpers.{key} must be a whole number from {lo} to {hi}")
    conn = patch.get("connectors")
    if isinstance(conn, dict):
        for name, cfg in conn.items():
            if name not in ("m365", "google"):
                raise ValidationFailed(f"Unknown connector '{name}'")
            if not isinstance(cfg, dict):
                raise ValidationFailed(f"connectors.{name} must be an object")
            for k in ("client_id", "tenant", "client_secret"):
                v = cfg.get(k)
                if v is not None and (not isinstance(v, str) or len(v) > 200 or any(c.isspace() for c in v)):
                    raise ValidationFailed(f"connectors.{name}.{k} must be text without spaces")


def _migrate(stored: dict) -> dict:
    """v2.9: configs saved with the old empty llama-server extra_args get the speed defaults once."""
    local = (stored.get("llm") or {}).get("local")
    if isinstance(local, dict) and int(local.get("extra_args_rev") or 1) < 2:
        if not local.get("extra_args"):
            local["extra_args"] = list(SPEED_ARGS)
        local["extra_args_rev"] = 2
    return stored


def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


_MISSING = object()


class Settings:
    """Thread-safe accessor around ``config.json``."""

    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "config.json")
        self._lock = threading.RLock()
        self._data = self._load()
        from core import policy as _policy

        self.policy = _policy.load()  # Group Policy (SPEC §35.2): pre-set and locked values

    # ---- persistence -------------------------------------------------
    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
                return _deep_merge(DEFAULT_CONFIG, _migrate(stored))
            except (OSError, json.JSONDecodeError):
                backup = self.path.with_suffix(".corrupt.json")
                try:
                    os.replace(self.path, backup)
                except OSError:
                    pass
        return copy.deepcopy(DEFAULT_CONFIG)

    def save(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    # ---- generic access ----------------------------------------------
    @property
    def data(self) -> dict[str, Any]:
        with self._lock:
            d = self.policy.apply_all(copy.deepcopy(self._data))
        d["workspaces"] = self.workspaces()
        return d

    def get(self, dotted: str, default: Any = None) -> Any:
        if dotted == "workspaces":
            return self.workspaces()
        cur: Any = self._data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                cur = _MISSING
                break
            cur = cur[part]
        val = self.policy.overlay(dotted, None if cur is _MISSING else cur)
        if val is None and cur is _MISSING:
            return default
        return copy.deepcopy(val)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        patch = copy.deepcopy(patch)
        for forbidden in ("secrets", "schema_version", "workspaces", "policy"):
            patch.pop(forbidden, None)
        self.policy.check_patch(patch)
        hitl = patch.get("hitl")
        if isinstance(hitl, dict) and hitl.get("tier3_requires_approval") is False:
            raise ValidationFailed("Tier 3 approval cannot be disabled")
        mode = patch.get("llm", {}).get("mode") if isinstance(patch.get("llm"), dict) else None
        if mode is not None and mode not in ("local", "cloud"):
            raise ValidationFailed("llm.mode must be 'local' or 'cloud'")
        agent = patch.get("agent")
        if isinstance(agent, dict):
            if agent.get("plan_mode") not in (None, "auto", "always", "off"):
                raise ValidationFailed("agent.plan_mode must be 'auto', 'always' or 'off'")
            if agent.get("preview_plan") not in (None, "risky", "always", "off"):
                raise ValidationFailed("agent.preview_plan must be 'risky', 'always' or 'off'")
        cr = patch.get("code_runner")
        if isinstance(cr, dict):
            for key, lo, hi in (("timeout_seconds", 5, 1800), ("memory_mb", 256, 16384)):
                if key in cr and not (isinstance(cr[key], int) and not isinstance(cr[key], bool)
                                      and lo <= cr[key] <= hi):
                    raise ValidationFailed(f"code_runner.{key} must be a whole number from {lo} to {hi}")
        if isinstance(cr, dict):
            if cr.get("online_help") not in (None, "off", "ask", "auto"):
                raise ValidationFailed("code_runner.online_help must be 'off', 'ask' or 'auto'")
            om = cr.get("online_model")
            if om is not None and (not isinstance(om, str) or len(om) > 120):
                raise ValidationFailed("code_runner.online_model must be a model name")
            if "share_samples" in cr and not isinstance(cr["share_samples"], bool):
                raise ValidationFailed("code_runner.share_samples must be true or false")
        _check_connected(patch)
        _check_team_report(patch)
        _check_v27(patch)
        pii = patch.get("pii")
        if isinstance(pii, dict) and pii.get("mode") not in (None, "warn", "auto_mask", "off"):
            raise ValidationFailed("pii.mode must be 'warn', 'auto_mask' or 'off'")
        audit = patch.get("audit")
        if isinstance(audit, dict) and "retention_days" in audit:
            try:
                days = int(audit["retention_days"])
            except (TypeError, ValueError):
                raise ValidationFailed("audit.retention_days must be a number of days")
            if not 1 <= days <= 3650:
                raise ValidationFailed("Keep the audit log between 1 and 3650 days")
            audit["retention_days"] = days
        local = (patch.get("llm", {}) or {}).get("local") if isinstance(patch.get("llm"), dict) else None
        if isinstance(local, dict) and "idle_unload_minutes" in local:
            try:
                idle = int(local["idle_unload_minutes"])
            except (TypeError, ValueError):
                raise ValidationFailed("llm.local.idle_unload_minutes must be a number of minutes")
            if not 0 <= idle <= 1440:
                raise ValidationFailed("Unload the model after 0 (never) to 1440 minutes")
            local["idle_unload_minutes"] = idle
        meet = patch.get("meetings")
        if isinstance(meet, dict):
            if "max_minutes" in meet:
                try:
                    mins = int(meet["max_minutes"])
                except (TypeError, ValueError):
                    raise ValidationFailed("meetings.max_minutes must be a number of minutes")
                if not 5 <= mins <= 600:
                    raise ValidationFailed("Recordings can be limited to between 5 and 600 minutes")
                meet["max_minutes"] = mins
            if "delete_audio_after" in meet:
                meet["delete_audio_after"] = bool(meet["delete_audio_after"])
            wid = meet.get("minutes_workspace_id")
            if wid and not any(w["id"] == wid for w in self.workspaces()):
                raise ValidationFailed("Choose an approved folder for meeting minutes")
        prov = (patch.get("llm", {}) or {}).get("cloud", {}) or {}
        if isinstance(prov, dict) and prov.get("provider") not in (None, *PROVIDERS):
            raise ValidationFailed(f"Unknown provider {prov.get('provider')}")
        with self._lock:
            self._data = _deep_merge(self._data, patch)
            self.save()
            return self.data

    def public(self) -> dict[str, Any]:
        """Config with secrets masked (safe to return to the UI)."""
        d = self.data
        stored = d.pop("secrets", {})
        keys = {}
        for p in PROVIDERS:
            val = None
            try:
                val = secrets.unprotect(stored.get(p))
            except Exception:
                val = None
            keys[p] = {"has_key": bool(val), "masked": secrets.mask(val)}
        d["llm"]["cloud"]["keys"] = keys
        d["models_dir"] = str(self.models_dir())
        d["policy"] = self.policy.public()
        if isinstance(d.get("team_report"), dict):
            d["team_report"].pop("webhook_url", None)  # a policy-set webhook is a secret too (SPEC §36.2)
        return d

    # ---- secrets -------------------------------------------------------
    def set_api_key(self, provider: str, key: str) -> None:
        if provider not in PROVIDERS:
            raise ValidationFailed(f"Unknown provider {provider}")
        if not key or not key.strip():
            raise ValidationFailed("API key is empty")
        from core.policy import PolicyLocked

        if self.policy.values.get("llm.mode") == "local":
            raise PolicyLocked("Your organisation does not allow online mode on this PC")
        if self.policy.allowed_providers is not None and provider not in self.policy.allowed_providers:
            raise PolicyLocked(f"Your organisation does not allow {provider}")
        with self._lock:
            self._data.setdefault("secrets", {})[provider] = secrets.protect(key.strip())
            self.save()

    def delete_api_key(self, provider: str) -> None:
        with self._lock:
            self._data.setdefault("secrets", {}).pop(provider, None)
            self.save()

    # generic DPAPI-protected secrets (OAuth tokens, MCP bearer tokens; SPEC §34.2) — never in public()
    def set_secret(self, name: str, value: str | None) -> None:
        with self._lock:
            store = self._data.setdefault("secrets", {})
            if value:
                store[name] = secrets.protect(value)
            else:
                store.pop(name, None)
            self.save()

    def secret(self, name: str) -> str | None:
        try:
            return secrets.unprotect(self._data.get("secrets", {}).get(name))
        except Exception:
            return None

    def api_key(self, provider: str) -> str | None:
        try:
            return secrets.unprotect(self._data.get("secrets", {}).get(provider))
        except Exception:
            return None

    # ---- workspaces ----------------------------------------------------
    def workspaces(self) -> list[dict[str, Any]]:
        with self._lock:
            own = copy.deepcopy(self._data.get("workspaces", []))
        pol = self.policy.folder_workspaces()
        seen = {os.path.normcase(w["path"]) for w in pol}
        return pol + [w for w in own if os.path.normcase(w["path"]) not in seen]

    def add_workspace(self, path: str, label: str | None, kind: str) -> dict[str, Any]:
        for ws in self.policy.folder_workspaces():
            if os.path.normcase(ws["path"]) == os.path.normcase(path):
                return ws
        if not self.policy.folder_allowed(path):
            from core.policy import PolicyLocked

            raise PolicyLocked("Your organisation allows only folders inside: " + "; ".join(self.policy.folders))
        with self._lock:
            for ws in self._data["workspaces"]:
                if os.path.normcase(ws["path"]) == os.path.normcase(path):
                    return copy.deepcopy(ws)
            ws = {"id": "ws_" + uuid.uuid4().hex[:8], "path": path, "label": label or Path(path).name or path,
                  "kind": kind}
            self._data["workspaces"].append(ws)
            self.save()
            return copy.deepcopy(ws)

    def remove_workspace(self, ws_id: str) -> bool:
        if any(w["id"] == ws_id for w in self.policy.folder_workspaces()):
            from core.policy import PolicyLocked

            raise PolicyLocked("This folder is set by your organisation and cannot be removed")
        with self._lock:
            before = len(self._data["workspaces"])
            self._data["workspaces"] = [w for w in self._data["workspaces"] if w["id"] != ws_id]
            changed = len(self._data["workspaces"]) != before
            if changed:
                self.save()
            return changed

    def workspace_roots(self) -> list[str]:
        return [w["path"] for w in self.workspaces()]

    # ---- misc ----------------------------------------------------------
    def models_dir(self) -> Path:
        custom = self.get("models_dir")
        if custom:
            p = Path(custom)
            p.mkdir(parents=True, exist_ok=True)
            return p
        return default_models_dir()
