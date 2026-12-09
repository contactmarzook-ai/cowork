"""OAuth 2.0 device-code sign-in for connectors and remote MCP servers (SPEC §34.2).

Tokens are stored DPAPI-protected in the settings secrets as ``oauth:<provider>`` and never returned to the UI.
Providers: ``m365``, ``google`` and ``mcp:<server id>``. HTTP goes through ``client()`` so tests can inject a
``httpx.MockTransport`` via ``TRANSPORT``.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

import httpx

from core.errors import Conflict, ValidationFailed
from core.online import require_online

TRANSPORT: httpx.BaseTransport | None = None  # tests
TIMEOUT = 20

M365_SCOPE = ("offline_access User.Read Files.Read.All Sites.Read.All Mail.Read Team.ReadBasic.All "
              "Channel.ReadBasic.All ChannelMessage.Send Chat.ReadWrite")  # Chat.ReadWrite: Teams chat (SPEC §38.4)
GOOGLE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"

_pending: dict[str, dict] = {}
_lock = threading.RLock()


def client(**kw: Any) -> httpx.Client:
    return httpx.Client(transport=TRANSPORT, timeout=TIMEOUT, **kw)


def provider_config(settings: Any, provider: str) -> dict:
    """{device_url, token_url, client_id, client_secret, scope, label} for a provider, or ValidationFailed."""
    if provider == "m365":
        tenant = settings.get("connectors.m365.tenant") or "organizations"
        base = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0"
        cfg = {"device_url": f"{base}/devicecode", "token_url": f"{base}/token", "scope": M365_SCOPE,
               "client_id": settings.get("connectors.m365.client_id") or "", "client_secret": "",
               "label": "Microsoft 365"}
    elif provider == "google":
        cfg = {"device_url": "https://oauth2.googleapis.com/device/code",
               "token_url": "https://oauth2.googleapis.com/token", "scope": GOOGLE_SCOPE,
               "client_id": settings.get("connectors.google.client_id") or "",
               "client_secret": settings.get("connectors.google.client_secret") or "", "label": "Google Drive"}
    elif provider.startswith("mcp:"):
        from tools import mcp_client

        sid = provider[4:]
        st = mcp_client.MANAGER.servers.get(sid) if mcp_client.MANAGER else None
        if st is None:
            raise ValidationFailed(f"MCP server '{sid}' is not configured")
        o = st.config.oauth or {}
        cfg = {"device_url": o.get("device_authorization_url", ""), "token_url": o.get("token_url", ""),
               "scope": o.get("scope", ""), "client_id": o.get("client_id", ""),
               "client_secret": o.get("client_secret", ""), "label": st.config.label}
        if not cfg["device_url"] or not cfg["token_url"]:
            raise ValidationFailed(f"{st.config.label}: add oauth.device_authorization_url and oauth.token_url "
                                   "to the server entry")
    else:
        raise ValidationFailed(f"Unknown connector '{provider}'")
    if not cfg["client_id"]:
        raise ValidationFailed(f"{cfg['label']}: no client ID yet. Your IT team registers the app and sets its "
                               "client ID in Settings → Connected (or by policy).")
    return cfg


def _form(cfg: dict, **extra: str) -> dict:
    data = {"client_id": cfg["client_id"], **extra}
    if cfg.get("client_secret"):
        data["client_secret"] = cfg["client_secret"]
    return data


def _require(settings: Any, provider: str) -> None:
    """Sign-in needs online mode, except Microsoft 365 for Teams chat, which may run with the local model."""
    if provider == "m365" and settings.get("teams_chat.enabled"):
        return
    require_online(settings, "Signing in")


def start(settings: Any, provider: str) -> dict:
    _require(settings, provider)
    cfg = provider_config(settings, provider)
    with client() as c:
        r = c.post(cfg["device_url"], data=_form(cfg, scope=cfg["scope"]))
    body = _json(r)
    if r.status_code >= 400 or "device_code" not in body:
        raise Conflict(f"{cfg['label']} sign-in could not start: {_err(body, r)}")
    interval = int(body.get("interval") or 5)
    expires = int(body.get("expires_in") or 900)
    with _lock:
        _pending[provider] = {"device_code": body["device_code"], "interval": interval,
                              "expires_at": time.time() + expires, "next_poll": 0.0}
    return {"provider": provider, "user_code": body.get("user_code"),
            "verification_uri": body.get("verification_uri") or body.get("verification_url"),
            "message": body.get("message"), "expires_in": expires, "interval": interval}


def poll(settings: Any, provider: str) -> dict:
    """One exchange attempt: {status: pending | signed_in | expired | denied, account?}."""
    _require(settings, provider)
    cfg = provider_config(settings, provider)
    with _lock:
        p = _pending.get(provider)
    if p is None:
        return {"provider": provider, **status(settings, provider)}
    if time.time() > p["expires_at"]:
        with _lock:
            _pending.pop(provider, None)
        return {"provider": provider, "status": "expired"}
    with client() as c:
        r = c.post(cfg["token_url"], data=_form(cfg, grant_type="urn:ietf:params:oauth:grant-type:device_code",
                                                 device_code=p["device_code"]))
    body = _json(r)
    err = body.get("error")
    if err in ("authorization_pending", "slow_down"):
        if err == "slow_down":
            p["interval"] += 5
        return {"provider": provider, "status": "pending", "interval": p["interval"]}
    with _lock:
        _pending.pop(provider, None)
    if err in ("expired_token", "code_expired"):
        return {"provider": provider, "status": "expired"}
    if err or "access_token" not in body:
        return {"provider": provider, "status": "denied", "error": _err(body, r)}
    _save(settings, provider, body)
    return {"provider": provider, **status(settings, provider)}


def _save(settings: Any, provider: str, body: dict, old: dict | None = None) -> None:
    tok = {"access_token": body["access_token"],
           "refresh_token": body.get("refresh_token") or (old or {}).get("refresh_token"),
           "expires_at": time.time() + int(body.get("expires_in") or 3600) - 60,
           "account": (old or {}).get("account") or _account(body),
           "scope": body.get("scope") or (old or {}).get("scope") or ""}
    settings.set_secret(f"oauth:{provider}", json.dumps(tok))


def _account(body: dict) -> str | None:
    """Best-effort account name from an id_token (no signature check: display only)."""
    idt = body.get("id_token")
    if not idt or idt.count(".") < 2:
        return None
    import base64

    try:
        seg = idt.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
        return claims.get("preferred_username") or claims.get("email") or claims.get("name")
    except Exception:
        return None


def _load(settings: Any, provider: str) -> dict | None:
    raw = settings.secret(f"oauth:{provider}")
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def status(settings: Any, provider: str) -> dict:
    tok = _load(settings, provider)
    with _lock:
        waiting = provider in _pending
    if tok:
        return {"status": "signed_in", "account": tok.get("account")}
    return {"status": "pending" if waiting else "signed_out"}


def granted_scope(settings: Any, provider: str) -> str:
    tok = _load(settings, provider)
    return str((tok or {}).get("scope") or "")


def signed_in(settings: Any, provider: str) -> bool:
    return _load(settings, provider) is not None


def sign_out(settings: Any, provider: str) -> dict:
    with _lock:
        _pending.pop(provider, None)
    settings.set_secret(f"oauth:{provider}", None)
    return {"provider": provider, "status": "signed_out"}


def access_token(settings: Any, provider: str) -> str:
    """A valid access token, refreshed when needed. Raises Conflict when the user must sign in again."""
    tok = _load(settings, provider)
    if tok is None:
        raise Conflict("Not signed in. Open Settings → Connected and sign in first.")
    if time.time() < float(tok.get("expires_at") or 0):
        return tok["access_token"]
    if not tok.get("refresh_token"):
        sign_out(settings, provider)
        raise Conflict("The sign-in has expired. Sign in again in Settings → Connected.")
    cfg = provider_config(settings, provider)
    with client() as c:
        r = c.post(cfg["token_url"], data=_form(cfg, grant_type="refresh_token", refresh_token=tok["refresh_token"],
                                                 scope=cfg["scope"]))
    body = _json(r)
    if r.status_code >= 400 or "access_token" not in body:
        sign_out(settings, provider)
        raise Conflict(f"The sign-in has expired ({_err(body, r)}). Sign in again in Settings → Connected.")
    _save(settings, provider, body, tok)
    return body["access_token"]


def _json(r: httpx.Response) -> dict:
    try:
        out = r.json()
        return out if isinstance(out, dict) else {}
    except ValueError:
        return {}


def _err(body: dict, r: httpx.Response) -> str:
    return str(body.get("error_description") or body.get("error") or f"HTTP {r.status_code}")[:300]
