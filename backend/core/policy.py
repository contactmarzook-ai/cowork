"""Group Policy (SPEC §35.2): IT pre-sets and locks settings.

Read once at start-up from ``HKLM\\Software\\Policies\\StarDesk`` and ``HKCU\\Software\\Policies\\StarDesk`` (the
computer value wins), or — for tests and non-Windows development — from the JSON file in ``COWORK_POLICY_FILE``.
Policies only restrict or pre-set; they never switch an online feature on.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.errors import CoworkError
from core.paths import IS_WINDOWS

log = logging.getLogger(__name__)

REG_PATH = r"Software\Policies\StarDesk"
PROVIDERS = ("openai", "anthropic", "openrouter")

# value name → (kind, description) — kept in step with deploy/policy/StarDesk.admx (a test checks it)
POLICIES: dict[str, str] = {
    "AllowOnlineMode": "dword", "LlmMode": "sz", "AllowedProviders": "sz", "ApprovedFolders": "multi_sz",
    "RestrictFoldersToApproved": "dword", "RequireApprovalForEdits": "dword", "PrivacyGuardMode": "sz",
    "AllowCodeRunner": "dword", "AllowConnectedFeatures": "dword", "AllowRemoteMcp": "dword",
    "AllowParallelHelpers": "dword", "WebAllowedDomains": "multi_sz", "M365ClientId": "sz", "M365Tenant": "sz",
    "GoogleClientId": "sz", "GoogleClientSecret": "sz", "UpdateFolder": "sz", "UpdatePublicKeys": "multi_sz",
    "AllowUnsignedUpdates": "dword",
    # v2.5 team reporting (SPEC §36.3)
    "TeamReporting": "dword", "TeamsWebhookUrl": "sz", "TeamReportLabel": "sz", "TeamReportHideFileNames": "dword",
    # v2.7 (SPEC §38)
    "AllowWebInLocalMode": "dword", "AllowOnlineCodeHelp": "dword", "AllowDesktopControl": "dword",
    "AllowTeamsChat": "dword", "TeamsChatRemoteApproval": "dword",
    # v2.10.1 (SPEC §42.7)
    "AllowVisualMode": "dword",
}
SECRET_VALUES = ("GoogleClientSecret", "TeamsWebhookUrl")  # never returned by GET /api/policy


class PolicyLocked(CoworkError):
    code, status = "POLICY_LOCKED", 403


@dataclass
class Policy:
    raw: dict[str, Any] = field(default_factory=dict)
    source: str | None = None
    values: dict[str, Any] = field(default_factory=dict)  # dotted setting key → locked value
    folders: list[str] = field(default_factory=list)
    restrict_folders: bool = False
    allowed_providers: list[str] | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.raw)

    # ---- settings overlay ---------------------------------------------
    def locked(self, dotted: str) -> bool:
        return any(k == dotted or k.startswith(dotted + ".") or dotted.startswith(k + ".") for k in self.values)

    def overlay(self, dotted: str, value: Any) -> Any:
        """The effective value of ``dotted`` with every locked key under it applied."""
        if dotted in self.values:
            return _copy(self.values[dotted])
        for k, v in self.values.items():
            if dotted.startswith(k + "."):  # a parent key is locked: read inside it
                cur: Any = v
                for part in dotted[len(k) + 1:].split("."):
                    if not isinstance(cur, dict) or part not in cur:
                        return value
                    cur = cur[part]
                return _copy(cur)
        inner = {k[len(dotted) + 1:]: v for k, v in self.values.items() if k.startswith(dotted + ".")}
        if not inner:
            return value
        out = _copy(value) if isinstance(value, dict) else {}
        for sub, v in inner.items():
            _set(out, sub, _copy(v))
        return out

    def apply_all(self, data: dict) -> dict:
        for k, v in self.values.items():
            _set(data, k, _copy(v))
        return data

    def check_patch(self, patch: dict) -> None:
        """Refuse a settings patch that would change a locked value (SPEC §35.2)."""
        for dotted, v in _leaves(patch):
            if any(dotted == k or dotted.startswith(k + ".") for k in self.values):
                if v != self.overlay(dotted, None):
                    raise PolicyLocked(f"'{dotted}' is managed by your organisation and cannot be changed here",
                                       {"key": dotted})
            elif v != {} and any(k.startswith(dotted + ".") for k in self.values):
                raise PolicyLocked(f"'{dotted}' is managed by your organisation and cannot be changed here",
                                   {"key": dotted})
        prov = ((patch.get("llm") or {}).get("cloud") or {}).get("provider") if isinstance(patch.get("llm"), dict) else None
        if prov and self.allowed_providers is not None and prov not in self.allowed_providers:
            raise PolicyLocked(f"Your organisation allows only: {', '.join(self.allowed_providers) or 'no online provider'}")

    # ---- folders ---------------------------------------------------------
    def folder_workspaces(self) -> list[dict]:
        return [{"id": "ws_pol_" + hashlib.sha1(os.path.normcase(p).encode()).hexdigest()[:6], "path": p,
                 "label": Path(p).name or p, "kind": "policy", "locked": True} for p in self.folders]

    def folder_allowed(self, path: str) -> bool:
        if not self.restrict_folders:
            return True
        p = os.path.normcase(os.path.abspath(path))
        for root in self.folders:
            r = os.path.normcase(os.path.abspath(root))
            if p == r or p.startswith(r.rstrip("\\/") + os.sep):
                return True
        return False

    def public(self) -> dict:
        return {"active": self.active, "source": self.source, "values": {k: v for k, v in self.raw.items()
                                                                          if k not in SECRET_VALUES},
                "locked": sorted(self.values), "folders": self.folders, "restrict_folders": self.restrict_folders,
                "allowed_providers": self.allowed_providers, "problems": self.problems}


def _copy(v: Any) -> Any:
    return json.loads(json.dumps(v)) if isinstance(v, (dict, list)) else v


def _set(d: dict, dotted: str, v: Any) -> None:
    parts = dotted.split(".")
    for p in parts[:-1]:
        if not isinstance(d.get(p), dict):
            d[p] = {}
        d = d[p]
    d[parts[-1]] = v


def _leaves(d: dict, prefix: str = ""):
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict) and v:
            yield from _leaves(v, key + ".")
        else:
            yield key, v


# ---------------------------------------------------------------------------
# reading
# ---------------------------------------------------------------------------
def _read_registry() -> tuple[dict, str | None]:  # pragma: no cover - windows only
    import winreg

    merged: dict[str, Any] = {}
    sources = []
    for hive, name in ((winreg.HKEY_CURRENT_USER, "HKCU"), (winreg.HKEY_LOCAL_MACHINE, "HKLM")):  # HKLM wins
        try:
            key = winreg.OpenKey(hive, REG_PATH)
        except OSError:
            continue
        with key:
            i = 0
            while True:
                try:
                    n, v, _t = winreg.EnumValue(key, i)
                except OSError:
                    break
                merged[n] = v
                i += 1
        sources.append(f"{name}\\{REG_PATH}")
    return merged, " + ".join(sources) or None


def read_raw() -> tuple[dict, str | None]:
    path = os.environ.get("COWORK_POLICY_FILE")
    if path:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            return (data if isinstance(data, dict) else {}), path
        except (OSError, ValueError) as e:
            log.warning("policy file %s unreadable: %s", path, e)
            return {}, path
    if IS_WINDOWS:
        try:
            return _read_registry()
        except Exception as e:  # pragma: no cover
            log.warning("policy registry unreadable: %s", e)
    return {}, None


def _as_list(v: Any) -> list[str]:
    if isinstance(v, str):
        v = [x for part in v.splitlines() for x in part.split(",")]
    return [str(x).strip() for x in (v or []) if str(x).strip()]


def _as_bool(v: Any) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v != 0
    if isinstance(v, str) and v.strip() in ("0", "1"):
        return v.strip() == "1"
    return None


def parse(raw: dict, source: str | None = None) -> Policy:
    p = Policy(raw={k: v for k, v in raw.items() if k in POLICIES}, source=source)
    for k in raw:
        if k not in POLICIES:
            p.problems.append(f"Unknown policy value '{k}' (ignored)")
    vals = p.values

    def flag(name: str) -> bool | None:
        if name not in raw:
            return None
        b = _as_bool(raw[name])
        if b is None:
            p.problems.append(f"{name} must be 0 or 1 (ignored)")
        return b

    if flag("AllowOnlineMode") is False:
        vals["llm.mode"] = "local"
    elif "LlmMode" in raw:
        if raw["LlmMode"] in ("local", "cloud"):
            vals["llm.mode"] = raw["LlmMode"]
        else:
            p.problems.append("LlmMode must be 'local' or 'cloud' (ignored)")
    if "AllowedProviders" in raw:
        provs = [x.lower() for x in _as_list(raw["AllowedProviders"])]
        bad = [x for x in provs if x not in PROVIDERS]
        if bad:
            p.problems.append(f"Unknown providers in AllowedProviders: {', '.join(bad)} (ignored)")
        p.allowed_providers = [x for x in provs if x in PROVIDERS]
    if "ApprovedFolders" in raw:
        p.folders = [str(Path(f)) for f in _as_list(raw["ApprovedFolders"]) if os.path.isabs(f)]
        if len(p.folders) != len(_as_list(raw["ApprovedFolders"])):
            p.problems.append("ApprovedFolders: only full paths are used")
    if flag("RestrictFoldersToApproved"):
        p.restrict_folders = True
        if not p.folders:
            p.problems.append("RestrictFoldersToApproved is set but ApprovedFolders is empty")
    if flag("RequireApprovalForEdits"):
        vals["hitl.tier2_requires_approval"] = True
    if "PrivacyGuardMode" in raw:
        if raw["PrivacyGuardMode"] in ("warn", "auto_mask"):
            vals["pii.mode"] = raw["PrivacyGuardMode"]
        else:
            p.problems.append("PrivacyGuardMode must be 'warn' or 'auto_mask' (ignored)")
    if flag("AllowCodeRunner") is False:
        vals["code_runner.enabled"] = False
    if flag("AllowConnectedFeatures") is False:
        vals.update({"web.enabled": False, "connectors.m365.enabled": False, "connectors.google.enabled": False,
                     "mcp.allow_remote": False, "teams_chat.enabled": False})
    if flag("AllowWebInLocalMode") is False:
        vals["web.local_mode"] = False
    if flag("AllowOnlineCodeHelp") is False or flag("AllowOnlineMode") is False:
        vals["code_runner.online_help"] = "off"
    if flag("AllowDesktopControl") is False:
        vals["desktop.enabled"] = False
    if flag("AllowVisualMode") is False:
        vals["visual.enabled"] = False
    if flag("AllowTeamsChat") is False:
        vals["teams_chat.enabled"] = False
    if flag("TeamsChatRemoteApproval") is False:
        vals["teams_chat.allow_approvals"] = False
    if flag("AllowRemoteMcp") is False:
        vals["mcp.allow_remote"] = False
    if flag("AllowParallelHelpers") is False:
        vals["helpers.enabled"] = False
    if "WebAllowedDomains" in raw:
        vals["web.allowed_domains"] = sorted({d.lower().lstrip("*.") for d in _as_list(raw["WebAllowedDomains"])})
    for name, key in (("M365ClientId", "connectors.m365.client_id"), ("M365Tenant", "connectors.m365.tenant"),
                      ("GoogleClientId", "connectors.google.client_id"),
                      ("GoogleClientSecret", "connectors.google.client_secret")):
        if name in raw and isinstance(raw[name], str) and raw[name].strip():
            vals[key] = raw[name].strip()
    if "UpdateFolder" in raw and str(raw["UpdateFolder"]).strip():
        vals["updates.folder"] = str(raw["UpdateFolder"]).strip()
    if "UpdatePublicKeys" in raw:
        vals["updates.public_keys"] = _as_list(raw["UpdatePublicKeys"])
    if flag("AllowUnsignedUpdates"):
        vals["updates.allow_unsigned"] = True
    # team reporting: the one policy that may switch a feature ON — IT reports to its own channel (SPEC §36.3)
    tr = flag("TeamReporting")
    if tr is not None:
        vals["team_report.enabled"] = tr
    if "TeamsWebhookUrl" in raw and str(raw["TeamsWebhookUrl"]).strip():
        from core.team_report import url_kind

        url = str(raw["TeamsWebhookUrl"]).strip()
        try:
            url_kind(url)
            vals["team_report.webhook_url"] = url
        except Exception:
            p.problems.append("TeamsWebhookUrl is not a Teams webhook address (ignored)")
    if "TeamReportLabel" in raw and isinstance(raw["TeamReportLabel"], str):
        vals["team_report.label"] = raw["TeamReportLabel"].strip()[:60]
    hide = flag("TeamReportHideFileNames")
    if hide is not None:
        vals["team_report.hide_file_names"] = hide
    return p


def load() -> Policy:
    raw, source = read_raw()
    pol = parse(raw, source)
    if pol.active:
        log.info("policy from %s: %s", source, sorted(pol.values))
    for msg in pol.problems:
        log.warning("policy: %s", msg)
    return pol
