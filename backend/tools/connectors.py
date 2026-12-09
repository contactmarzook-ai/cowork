"""Connector gallery (SPEC §34.3): Microsoft 365 (Graph) and Google Drive. Opt-in, online mode only.

Search tools are Tier 1; downloads are Tier 2 (a new copy in an approved folder, undo deletes it); posting to Teams
is Tier 3 and cannot be undone. Everything that comes back is framed as external content.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from core import oauth, online
from core.errors import CoworkError
from security.backup import unique_path
from tools.base import ToolContext, ToolResult, tool
from tools.preview import text_preview

GRAPH = "https://graph.microsoft.com/v1.0"
DRIVE = "https://www.googleapis.com/drive/v3"
MAX_DOWNLOAD = 200 * 1024 * 1024
GOOGLE_EXPORT = {
    "application/vnd.google-apps.document":
        ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
    "application/vnd.google-apps.spreadsheet":
        ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "application/vnd.google-apps.presentation":
        ("application/vnd.openxmlformats-officedocument.presentationml.presentation", ".pptx"),
}
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _on(provider: str) -> bool:
    s = online.SETTINGS
    return online.feature_on(provider) and s is not None and oauth.signed_in(s, provider)


class ConnectorError(CoworkError):
    code, status = "CONNECTOR_ERROR", 502


def _call(ctx: ToolContext, provider: str, method: str, url: str, **kw: Any) -> httpx.Response:
    if not online.feature_on(provider, ctx.settings):
        raise ConnectorError("This connector is off (Settings → Connected; online mode only)")
    token = oauth.access_token(ctx.settings, provider)
    with oauth.client(follow_redirects=True) as c:
        r = c.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kw)
    if r.status_code == 401:
        raise ConnectorError("The connector refused the sign-in (401). Sign in again in Settings → Connected.")
    if r.status_code >= 400:
        try:
            err = r.json().get("error")
            msg = err.get("message") if isinstance(err, dict) else err
        except ValueError:
            msg = None
        raise ConnectorError(f"{provider} request failed (HTTP {r.status_code}){': ' + str(msg)[:200] if msg else ''}")
    return r


def _target_folder(ctx: ToolContext, folder: str | None, default_name: str) -> Path:
    if folder:
        return ctx.path(folder)
    ws = ctx.settings.workspaces()
    if not ws:
        raise ConnectorError("Approve a folder first (Settings → Folders) so the file has somewhere to go")
    return ctx.path(str(Path(ws[0]["path"]) / default_name))


def _save_download(ctx: ToolContext, tool_name: str, args: dict, folder: Path, name: str, content: bytes,
                   source: str) -> ToolResult:
    safe = _BAD_CHARS.sub("_", name).strip(" .") or "download"
    op = ctx.begin_op(tool_name, 2, args)
    created_folder = not folder.exists()
    if created_folder:
        folder.mkdir(parents=True)
        op.created(folder)
    dest = unique_path(folder / safe)
    ctx.path(str(dest))  # inside the sandbox
    dest.write_bytes(content)
    op.created(dest)
    op_id = op.commit(f"Downloaded {dest.name} from {source}")
    return ToolResult(True, f"Saved a copy of '{name}' from {source} as {dest}", data={"path": str(dest)},
                      op_id=op_id, outputs=[str(dest)])


# ---------------------------------------------------------------------------
# Microsoft 365
# ---------------------------------------------------------------------------
class QueryArgs(BaseModel):
    query: str = Field(..., min_length=1, max_length=200)


class M365DownloadArgs(BaseModel):
    drive_id: str = Field(..., max_length=200)
    item_id: str = Field(..., max_length=200)
    folder: str | None = Field(None, description="Approved folder for the copy (default: first workspace)")


class TeamsPostArgs(BaseModel):
    team_id: str = Field(..., max_length=200)
    channel_id: str = Field(..., max_length=300)
    text: str = Field(..., min_length=1, max_length=4000)


@tool("m365_search_files", tier=1, risk="read", group="m365", available=lambda: _on("m365"),
      summarize=lambda a: f"Search Microsoft 365 files: {getattr(a, 'query', '')[:60]}")
def m365_search_files(ctx: ToolContext, a: QueryArgs) -> ToolResult:
    """Search OneDrive and SharePoint Online files. Returns names, links and ids for m365_download."""
    refusal = online.outbound_check(a.query)
    if refusal:
        return ToolResult(False, refusal)
    body = {"requests": [{"entityTypes": ["driveItem"], "query": {"queryString": a.query}, "size": 15}]}
    try:
        r = _call(ctx, "m365", "POST", f"{GRAPH}/search/query", json=body)
    except CoworkError as e:
        return ToolResult(False, e.message)
    hits = []
    for v in r.json().get("value", []):
        for c in v.get("hitsContainers", []):
            for h in c.get("hits", []):
                res = h.get("resource", {})
                ref = res.get("parentReference", {})
                hits.append({"name": res.get("name"), "url": res.get("webUrl"), "modified": res.get("lastModifiedDateTime"),
                             "drive_id": ref.get("driveId"), "item_id": res.get("id"),
                             "folder": ref.get("path") or ref.get("siteId")})
    lines = [f"{i + 1}. {h['name']} ({(h['modified'] or '')[:10]}) <{h['url']}> drive_id={h['drive_id']} "
             f"item_id={h['item_id']}" for i, h in enumerate(hits)]
    text = "\n".join(lines) or "No files found"
    return ToolResult(True, f"Found {len(hits)} file(s) in Microsoft 365",
                      data={"count": len(hits), "content": online.frame("Microsoft 365", text)},
                      preview=text_preview(text, source="Microsoft 365"))


@tool("m365_download", tier=2, risk="create", group="m365", available=lambda: _on("m365"),
      summarize=lambda a: "Download a file from Microsoft 365")
def m365_download(ctx: ToolContext, a: M365DownloadArgs) -> ToolResult:
    """Save a copy of a OneDrive/SharePoint file into an approved folder (ids from m365_search_files)."""
    try:
        folder = _target_folder(ctx, a.folder, "Downloads from Microsoft 365")
        base = f"{GRAPH}/drives/{a.drive_id}/items/{a.item_id}"
        meta = _call(ctx, "m365", "GET", base, params={"$select": "name,size,file,folder"}).json()
        if "folder" in meta or "file" not in meta:
            return ToolResult(False, f"'{meta.get('name')}' is a folder, not a file")
        if int(meta.get("size") or 0) > MAX_DOWNLOAD:
            return ToolResult(False, "The file is larger than 200 MB")
        content = _call(ctx, "m365", "GET", f"{base}/content").content
    except CoworkError as e:
        return ToolResult(False, e.message)
    return _save_download(ctx, "m365_download", a.model_dump(), folder, meta.get("name") or "download", content,
                          "Microsoft 365")


@tool("m365_search_mail", tier=1, risk="read", group="m365", available=lambda: _on("m365"),
      summarize=lambda a: f"Search Outlook 365 mail: {getattr(a, 'query', '')[:60]}")
def m365_search_mail(ctx: ToolContext, a: QueryArgs) -> ToolResult:
    """Search Outlook 365 (online mailbox) messages: subject, sender, date, preview and link."""
    refusal = online.outbound_check(a.query)
    if refusal:
        return ToolResult(False, refusal)
    q = a.query.replace('"', "")
    try:
        r = _call(ctx, "m365", "GET", f"{GRAPH}/me/messages",
                  params={"$search": f'"{q}"', "$top": "15",
                          "$select": "subject,from,receivedDateTime,bodyPreview,webLink"})
    except CoworkError as e:
        return ToolResult(False, e.message)
    lines = []
    for i, m in enumerate(r.json().get("value", [])):
        sender = ((m.get("from") or {}).get("emailAddress") or {})
        lines.append(f"{i + 1}. {m.get('subject')} — {sender.get('name') or sender.get('address')} "
                     f"({(m.get('receivedDateTime') or '')[:10]}): {(m.get('bodyPreview') or '')[:200]}")
    text = "\n".join(lines) or "No messages found"
    return ToolResult(True, f"Found {len(lines)} message(s) in Outlook 365",
                      data={"count": len(lines), "content": online.frame("Outlook 365", text)},
                      preview=text_preview(text, source="Outlook 365"))


class NoArgs(BaseModel):
    pass


@tool("teams_list_channels", tier=1, risk="read", group="teams", available=lambda: _on("m365"),
      summarize=lambda a: "List my Teams channels")
def teams_list_channels(ctx: ToolContext, a: NoArgs) -> ToolResult:
    """List the user's Teams and their channels (ids for teams_post_message)."""
    try:
        teams = _call(ctx, "m365", "GET", f"{GRAPH}/me/joinedTeams").json().get("value", [])[:20]
        lines = []
        for t in teams:
            chans = _call(ctx, "m365", "GET", f"{GRAPH}/teams/{t['id']}/channels").json().get("value", [])
            for ch in chans[:30]:
                lines.append(f"{t.get('displayName')} / {ch.get('displayName')}: team_id={t['id']} "
                             f"channel_id={ch.get('id')}")
    except CoworkError as e:
        return ToolResult(False, e.message)
    text = "\n".join(lines) or "No Teams channels"
    return ToolResult(True, f"Found {len(lines)} Teams channel(s)",
                      data={"count": len(lines), "content": online.frame("Microsoft Teams", text)},
                      preview=text_preview(text, source="Microsoft Teams"))


def _teams_describe(ctx: ToolContext, a: TeamsPostArgs) -> dict:
    return {"title": "Post to a Teams channel (cannot be undone)",
            "preview": text_preview(a.text, source="Teams message — everyone in the channel will see it")}


@tool("teams_post_message", tier=3, risk="send", group="teams", available=lambda: _on("m365"),
      describe=_teams_describe, editable_fields=["text"], summarize=lambda a: "Post a message to Teams")
def teams_post_message(ctx: ToolContext, a: TeamsPostArgs) -> ToolResult:
    """Post a message to a Teams channel. Always asks the user first; cannot be undone."""
    refusal = online.outbound_check(a.text)
    if refusal:
        return ToolResult(False, refusal)
    try:
        r = _call(ctx, "m365", "POST", f"{GRAPH}/teams/{a.team_id}/channels/{a.channel_id}/messages",
                  json={"body": {"contentType": "text", "content": a.text}})
    except CoworkError as e:
        return ToolResult(False, e.message)
    op = ctx.begin_op("teams_post_message", 3, {"team_id": a.team_id, "channel_id": a.channel_id, "text": a.text})
    op_id = op.commit("Posted a message to Teams (cannot be undone)")
    return ToolResult(True, "Posted to the Teams channel", data={"id": r.json().get("id"),
                                                                 "url": r.json().get("webUrl")}, op_id=op_id)


# ---------------------------------------------------------------------------
# Google Drive
# ---------------------------------------------------------------------------
class GDriveDownloadArgs(BaseModel):
    file_id: str = Field(..., max_length=200)
    folder: str | None = Field(None, description="Approved folder for the copy (default: first workspace)")


@tool("gdrive_search", tier=1, risk="read", group="gdrive", available=lambda: _on("google"),
      summarize=lambda a: f"Search Google Drive: {getattr(a, 'query', '')[:60]}")
def gdrive_search(ctx: ToolContext, a: QueryArgs) -> ToolResult:
    """Search Google Drive files by name and content. Returns names, links and file ids for gdrive_download."""
    refusal = online.outbound_check(a.query)
    if refusal:
        return ToolResult(False, refusal)
    q = a.query.replace("\\", "\\\\").replace("'", "\\'")
    try:
        r = _call(ctx, "google", "GET", f"{DRIVE}/files",
                  params={"q": f"fullText contains '{q}' and trashed = false", "pageSize": "15",
                          "fields": "files(id,name,mimeType,modifiedTime,webViewLink)"})
    except CoworkError as e:
        return ToolResult(False, e.message)
    files = r.json().get("files", [])
    lines = [f"{i + 1}. {f.get('name')} ({(f.get('modifiedTime') or '')[:10]}) <{f.get('webViewLink')}> "
             f"file_id={f.get('id')}" for i, f in enumerate(files)]
    text = "\n".join(lines) or "No files found"
    return ToolResult(True, f"Found {len(files)} file(s) in Google Drive",
                      data={"count": len(files), "content": online.frame("Google Drive", text)},
                      preview=text_preview(text, source="Google Drive"))


@tool("gdrive_download", tier=2, risk="create", group="gdrive", available=lambda: _on("google"),
      summarize=lambda a: "Download a file from Google Drive")
def gdrive_download(ctx: ToolContext, a: GDriveDownloadArgs) -> ToolResult:
    """Save a copy of a Google Drive file into an approved folder; Google Docs/Sheets/Slides become Office files."""
    try:
        folder = _target_folder(ctx, a.folder, "Downloads from Google Drive")
        meta = _call(ctx, "google", "GET", f"{DRIVE}/files/{a.file_id}", params={"fields": "name,mimeType,size"}).json()
        name, mime = meta.get("name") or "download", meta.get("mimeType", "")
        if mime == "application/vnd.google-apps.folder":
            return ToolResult(False, f"'{name}' is a folder, not a file")
        if mime in GOOGLE_EXPORT:
            target, ext = GOOGLE_EXPORT[mime]
            content = _call(ctx, "google", "GET", f"{DRIVE}/files/{a.file_id}/export", params={"mimeType": target}).content
            name = name if name.lower().endswith(ext) else name + ext
        elif mime.startswith("application/vnd.google-apps."):
            return ToolResult(False, f"'{name}' is a Google {mime.rsplit('.', 1)[-1]} and cannot be downloaded")
        else:
            if int(meta.get("size") or 0) > MAX_DOWNLOAD:
                return ToolResult(False, "The file is larger than 200 MB")
            content = _call(ctx, "google", "GET", f"{DRIVE}/files/{a.file_id}", params={"alt": "media"}).content
    except CoworkError as e:
        return ToolResult(False, e.message)
    return _save_download(ctx, "gdrive_download", a.model_dump(), folder, name, content, "Google Drive")
