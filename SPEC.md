# Cowork Desktop — Technical Specification

**Status:** v1.0 as built (all 5 phases implemented) · **Owner:** product/engineering · **Last updated:** 2026-12-08

This document is the contract for every build phase. If code and SPEC disagree, fix one of them in the same change. Each section ends with explicit **Decisions** so later phases don't have to reopen them.

---

## 0. As-built notes (v1.0)

Where the implementation differs from the original Phase 1 plan below, this section wins.

| Area | As built |
|---|---|
| Backend layout | Shared plumbing lives in `backend/core/` (`paths`, `settings`, `db`, `errors`). The agent is `agent/graph.py` (LangGraph) plus `agent/service.py` (runs, SSE, approvals, threads). The API is a single `api/app.py`. |
| Live plan (§5) | No extra "plan" LLM call, which doubled latency on CPU. The plan is built from the tool calls the model makes. Each call becomes a step (`plan`, `step.updated`), and `plan` events always carry current statuses. |
| Tool set (§6) | Trimmed to 28 tools (10 files, 6 Excel, 5 PDF/OCR, 7 Outlook) so small local models stay accurate: `image_ocr` and `pdf_inspect` are folded into `pdf_extract_text` (PDF *or* image, with `ocr=auto\|force\|off`). `excel_query` is `excel_transform` without `output_path` (Tier 1 preview). `file_info`, `onedrive_locations` and `outlook_status` are app endpoints, not tools. Extra Excel ops: `drop_columns`, `fill_na`, `replace`, `limit`, `total_row`. `read_text_file` also reads `.docx`. `pdf_create_report` accepts simple Markdown (`content`) or `blocks`. |
| Tool routing | `agent/prompts.py` offers only the tool groups relevant to the request (files always, plus Excel, PDF or Outlook by keywords) in local mode. All tools in cloud mode. |
| HITL (§7.1) | Graph nodes are `agent`, `tools_auto` and `tools_gated` (`interrupt_before=["tools_gated"]`). Tier 3 always routes to `tools_gated`, and so does Tier 2 when `hitl.tier2_requires_approval`. The gated node refuses to run unless the resume carries `configurable.approved=True`. Approval IDs are tied to the checkpoint, so stale approvals get `409`. A new chat message while an approval is pending auto-rejects it ("user sent a new message"), so the conversation never has dangling tool calls. |
| Chat API (§4.6) | `POST /api/chat/stream` returns the thread id in the `X-Thread-Id` header (a thread is created if `thread_id` is omitted). `DELETE /api/chat/threads/{id}` added. A second concurrent run on one thread gets `409`. |
| LLM states (§7.4) | `ready\|starting\|stopped\|error\|mock\|no_model`. Mock mode (no `llama-server` binary) uses an in-process model that is honest about being a mock and can demo `list_dir`. |
| Networking | Loopback traffic (backend → llama-server) ignores `HTTP(S)_PROXY` (`trust_env=False`), because corporate proxy variables otherwise break the local engine. Hugging Face downloads honour the proxy. A `hf_endpoint` setting or `HF_ENDPOINT` supports mirrors. |
| Packaging (§11) | PyInstaller `console=True` (Electron spawns it hidden), so `--self-test` output and logs work. Electron main and preload are emitted as `.cjs`. The installer copies `models\*.gguf` found next to `Setup.exe`, and any model baked in with `-BundleModel`, into `%APPDATA%\CoworkDesktop\models`. |
| CI | `.github/workflows/build-windows.yml`: Linux runs tests (backend + frontend). Windows builds the installer, installs it silently, runs `--self-test` on the installed backend, then runs `scripts/smoke_test.py` against the installed app with the real `llama-server` and the Qwen2.5-0.5B GGUF. It uploads the Setup `.exe`, a portable zip and SHA256SUMS, and publishes a GitHub Release on `v*` tags. |

---

## 1. Product summary

Cowork Desktop is an offline-first Windows desktop AI coworker. A non-technical user installs one `CoworkDesktop-Setup-<version>.exe`, types a request in plain language, and the app turns it into safe, reviewable actions on:

- local files and the local **OneDrive sync folder**
- **Excel** workbooks (`.xlsx`)
- **PDFs** (digital and scanned) and **images** (`.png/.jpg/.jpeg/.tif/.tiff`) via offline OCR
- **Classic Outlook** (desktop, COM-automatable; "New Outlook" is not supported)

Everything runs on the user's machine. No Python, Ollama, LM Studio, or other runtime is required. An online API mode (OpenAI / Anthropic / OpenRouter) is optional.

### 1.1 Target user and machine

| Item | Target |
|---|---|
| User | Office/finance/ops staff; no command line |
| OS | Windows 10 22H2+ / Windows 11, x64 |
| RAM | 8 GB minimum (3–4B model), 16 GB recommended (7B model) |
| GPU | Not required. Vulkan build used opportunistically |
| Disk | ~600 MB app + 2–5 GB per model |
| Network | Not required after install if a `.gguf` is supplied (air-gapped path, §11.4) |
| Admin rights | Not required (per-user NSIS install) |

### 1.2 Non-goals (v1)

- New Outlook / Outlook on the web / Microsoft Graph (need cloud auth — v2).
- macOS / Linux installers (the backend runs on Linux for dev and CI only).
- Automatic email **sending**. v1 creates drafts; sending is a Tier 3 action and only runs after approval (§7).
- Multi-user / server deployment.

---

## 2. System architecture

```
┌──────────────────────────── Electron app (CoworkDesktop.exe) ────────────────────────────┐
│ Main process (electron/main.ts)                                                           │
│  • picks free port P, generates session token T                                           │
│  • spawns backend sidecar:  resources/backend/cowork-backend.exe --port P                 │
│  • waits for GET /health, then opens the window                                           │
│  • IPC: native folder/file pickers, open-in-Explorer, app version                         │
│  • on quit: POST /api/system/shutdown → wait 5 s → kill process tree                      │
│                                                                                           │
│ Renderer (React + TS + Tailwind, Vite)  ── HTTP + SSE (127.0.0.1:P, X-Cowork-Token: T) ──┐ │
└──────────────────────────────────────────────────────────────────────────────────────────┼─┘
                                                                                           │
┌──────────────────── Backend sidecar (PyInstaller --onedir, FastAPI) ◄──────────────────────┘
│  api/        REST + SSE routes
│  agent/      LangGraph graph, SQLite checkpointer, HITL tiers
│  tools/      files · excel · pdf_ocr · outlook
│  security/   sandbox guard · backup/undo · secrets (DPAPI)
│  llm/        llama_manager (sidecar lifecycle) · router (local/cloud) · models (catalog/download)
│
│  spawns ──► resources/bin/llama-server.exe  --host 127.0.0.1 --port Q  -m <model>.gguf --jinja
└───────────────────────────────────────────────────────────────────────────────────────────
                                  │ (optional, online mode only)
                                  ▼
                 api.openai.com · api.anthropic.com · openrouter.ai
```

### 2.1 Process ownership

- **Electron owns the backend.** The backend owns `llama-server`. Each parent kills its child on exit.
- On Windows both children are attached to a **Job Object** with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. If the parent crashes, Windows kills the children, so no `llama-server.exe` is left using RAM. The backend creates the job for `llama-server`. Electron uses `taskkill /T /F` as the fallback for the backend tree.
- At startup the backend writes `llama.pid`. On the next start it kills a stale `llama-server.exe` whose PID and image path match.

### 2.2 Decisions

| # | Decision | Rationale |
|---|---|---|
| D1 | Backend binds **127.0.0.1 only** on a random free port chosen by Electron | No firewall prompt, nothing reachable from the LAN |
| D2 | Every request needs header `X-Cowork-Token` (32-byte random, passed via env `COWORK_TOKEN`) | Other local processes or web pages cannot drive the agent. SSE uses the `?token=` query param because `EventSource` can't set headers |
| D3 | `llama-server` is started with `--jinja` | Turns on native OpenAI-style tool calling from the model's chat template |
| D4 | One model is loaded at a time | Predictable RAM use on 8–16 GB machines |
| D5 | Backend Python packages are top-level (`llm`, `security`, `tools`, `agent`, `api`) under `backend/`, entry `backend/main.py` | Matches the phase prompts. Frozen as `cowork-backend.exe` |
| D6 | Outlook COM runs on **one dedicated STA thread** (single-worker executor, `pythoncom.CoInitialize()` once) | COM objects are apartment-bound. FastAPI worker threads cannot share them safely |

---

## 3. Runtime layout and data locations

### 3.1 Installed layout (per-user NSIS, default `%LOCALAPPDATA%\Programs\CoworkDesktop\`)

```
CoworkDesktop\
├── CoworkDesktop.exe                 Electron
├── resources\
│   ├── app.asar                      React build + electron main
│   ├── backend\                      PyInstaller --onedir output
│   │   ├── cowork-backend.exe
│   │   └── _internal\                Python runtime, DLLs, rapidocr ONNX models
│   └── bin\
│       ├── llama-server.exe          llama.cpp Windows release (CPU or Vulkan)
│       └── *.dll                     ggml / llama DLLs shipped with it
└── Uninstall CoworkDesktop.exe
```

### 3.2 User data (writable, no admin) — `%APPDATA%\CoworkDesktop\`

```
%APPDATA%\CoworkDesktop\
├── config.json                       settings (schema §4.4)
├── cowork.db                         SQLite: backup index, run log
├── checkpoints.db                    SQLite: LangGraph checkpointer
├── models\                           *.gguf (user drops files here or downloads)
├── logs\backend.log, llama.log       rotating, 5 × 5 MB
└── llama.pid
```

In **dev mode** (`COWORK_DEV=1`) the data dir is `<repo>/.devdata/` and the models dir is `<repo>/models/`.

Resolution order for the models dir: `config.models_dir` → `%APPDATA%\CoworkDesktop\models` → `<install>\models` (read-only, for pre-seeded installs).

### 3.3 Per-workspace history

Each approved workspace root gets a hidden `<root>\.cowork_history\` directory (set to `FILE_ATTRIBUTE_HIDDEN` on Windows). Backups are stored as `<UTC yyyyMMdd-HHmmss-fff>_<op-id8>_<original-filename>`. Metadata lives in `cowork.db` (§8.2). `.cowork_history` is excluded from all list/search tools.

---

## 4. Backend HTTP API

Base URL `http://127.0.0.1:<P>`. JSON bodies. All routes except `GET /health` need `X-Cowork-Token`. Errors look like this:

```json
{ "error": { "code": "SANDBOX_VIOLATION", "message": "Path is outside approved workspaces", "details": { "path": "C:\\Windows\\win.ini" } } }
```

Standard error codes: `UNAUTHORIZED` (401), `NOT_FOUND` (404), `VALIDATION_ERROR` (422), `SANDBOX_VIOLATION` (403), `OUTLOOK_UNAVAILABLE` (409), `MODEL_NOT_READY` (503), `LLM_ERROR` (502), `CONFLICT` (409), `INTERNAL` (500).

### 4.1 System

| Method | Path | Body / Query | Response |
|---|---|---|---|
| GET | `/health` | — | `{ "status":"ok", "version":"1.0.0", "llm": {"mode":"local","state":"ready\|starting\|stopped\|error\|mock","model":"qwen2.5-3b-instruct-q4_k_m.gguf"} }` |
| GET | `/api/system/info` | — | `{ "platform":"win32", "data_dir", "models_dir", "onedrive": [{"kind":"personal\|commercial","path"}], "outlook": {"available":bool,"reason":str\|null,"profile":str\|null}, "cpu_threads":int, "ram_gb":float }` |
| POST | `/api/system/shutdown` | — | `202`. Stops llama-server, flushes DBs, exits |

### 4.2 Onboarding

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/onboarding/status` | — | `{ "completed":bool, "steps": {"workspaces":bool,"outlook":"connected\|skipped\|unavailable\|pending","model":bool} }` |
| GET | `/api/onboarding/detect` | — | `{ "onedrive":[...], "outlook":{...}, "models":[ModelInfo], "suggested_workspaces":[path] }` (Documents, Desktop, OneDrive roots) |
| POST | `/api/onboarding/complete` | `{ "workspaces":[path], "outlook":"connected\|skipped" }` | `{ "completed":true }` |

### 4.3 Workspaces

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/workspaces` | — | `[{ "id", "path", "label", "kind":"local\|onedrive", "exists":bool }]` |
| POST | `/api/workspaces` | `{ "path", "label"? }` | Workspace. Rejects drive roots (`C:\`), `%WINDIR%`, `Program Files`, the app's own data dir and paths that don't exist |
| DELETE | `/api/workspaces/{id}` | — | `204` (files are not touched) |
| GET | `/api/workspaces/{id}/tree` | `?path=<rel>&depth=1` | `[{ "name","rel_path","type":"file\|dir","size","modified" }]` (lazy tree for the left pane) |
| GET | `/api/files/preview` | `?path=<abs>` | Preview payload (§4.8) |

### 4.4 Settings

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/settings` | — | Config with secrets masked (`"sk-…a1b2"`, `has_key:true`) |
| PATCH | `/api/settings` | partial config | updated config. Changing `llm.local.*` restarts llama-server |
| PUT | `/api/settings/api-keys/{provider}` | `{ "api_key" }` | `{ "provider", "has_key":true }`. Encrypted with DPAPI (§9.4) |
| DELETE | `/api/settings/api-keys/{provider}` | — | `204` |
| POST | `/api/settings/test-llm` | — | `{ "ok":bool, "latency_ms", "model", "supports_tools":bool, "error"? }` |

`config.json` schema (v1):

```json
{
  "schema_version": 1,
  "onboarding_completed": false,
  "workspaces": [{ "id": "ws_8f3a", "path": "C:\\Users\\ana\\OneDrive - Contoso\\Finance", "label": "Finance", "kind": "onedrive" }],
  "llm": {
    "mode": "local",
    "local": {
      "model_file": "qwen2.5-3b-instruct-q4_k_m.gguf",
      "ctx_size": 8192,
      "threads": 0,
      "gpu_layers": 0,
      "extra_args": []
    },
    "cloud": {
      "provider": "openai",
      "models": { "openai": "gpt-4.1-mini", "anthropic": "claude-sonnet-5-5", "openrouter": "qwen/qwen-2.5-72b-instruct" },
      "base_urls": {
        "openai": "https://api.openai.com/v1",
        "anthropic": "https://api.anthropic.com/v1/",
        "openrouter": "https://openrouter.ai/api/v1"
      }
    },
    "temperature": 0.2,
    "max_tool_iterations": 15
  },
  "hitl": { "tier2_requires_approval": false, "tier3_requires_approval": true },
  "models_dir": null,
  "outlook": { "enabled": true },
  "ocr": { "min_chars_per_page": 25, "dpi": 250 },
  "telemetry": false
}
```

`threads: 0` means auto (physical cores − 1, minimum 2). `tier3_requires_approval` is fixed at `true`. The API rejects any change to it.

### 4.5 Models

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/models` | — | `{ "active": "file.gguf", "models_dir", "installed":[ModelInfo], "catalog":[CatalogEntry] }` |
| POST | `/api/models/import` | `{ "path": "D:\\usb\\model.gguf", "mode":"copy\|move" }` | ModelInfo. Validates the GGUF magic bytes `GGUF` and that the file is larger than 100 MB |
| POST | `/api/models/download` | `{ "catalog_id" }` | `{ "download_id" }` |
| GET | `/api/models/download/{download_id}/events` | SSE | `progress {bytes,total,speed_bps}` → `verifying` → `done {model}` / `error {message}` |
| DELETE | `/api/models/download/{download_id}` | — | cancels and removes the `.part` file |
| POST | `/api/models/activate` | `{ "file" }` | `{ "state":"starting" }`. Graceful llama-server restart |
| DELETE | `/api/models/{file}` | — | sends the file to the Recycle Bin. `409` if it is the active model |

`ModelInfo = { file, size_bytes, quant?, params?, active:bool }`

Downloads go to `<models_dir>/<file>.part`. They resume with HTTP `Range`, verify SHA-256 when the catalog provides one, then do an atomic rename. URL pattern: `https://huggingface.co/<repo>/resolve/main/<file>`. The download honours system proxy env vars.

**Recommended catalog** (shipped as `backend/llm/catalog.json`; checksums pinned in Phase 2):

| catalog_id | HF repo | File | Size | Min RAM | Notes |
|---|---|---|---|---|---|
| `qwen2.5-3b` | `Qwen/Qwen2.5-3B-Instruct-GGUF` | `qwen2.5-3b-instruct-q4_k_m.gguf` | ~2.0 GB | 8 GB | **Default.** Fast on CPU, reliable tool calls |
| `qwen3-4b` | `Qwen/Qwen3-4B-GGUF` | `Qwen3-4B-Q4_K_M.gguf` | ~2.5 GB | 8 GB | Stronger reasoning. Thinking is disabled with `/no_think` in the system prompt |
| `qwen2.5-7b` | `bartowski/Qwen2.5-7B-Instruct-GGUF` | `Qwen2.5-7B-Instruct-Q4_K_M.gguf` | ~4.7 GB | 16 GB | Best quality, single file |

### 4.6 Chat / agent

| Method | Path | Body | Response |
|---|---|---|---|
| POST | `/api/chat/threads` | `{ "title"? }` | `{ "thread_id" }` |
| GET | `/api/chat/threads` | — | `[{ thread_id, title, updated_at }]` |
| GET | `/api/chat/threads/{id}` | — | `{ thread_id, messages:[...], pending_approval: ApprovalPayload\|null }` |
| POST | `/api/chat/stream` | `{ "thread_id", "message", "context_files":[abs path] }` | **SSE** stream (§5) |
| POST | `/api/chat/approve` | `{ "thread_id", "approval_id", "decision":"approve\|reject", "edited_args"?:{call_id: args} , "comment"? }` | **SSE** stream that resumes the run |
| POST | `/api/chat/cancel` | `{ "thread_id" }` | `202`. Stops after the current tool finishes |

`context_files` must be inside a workspace. They are added to the system context as a file list with a short preview (first 2 KB of text, sheet names, or PDF page count).

### 4.7 History / undo

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/history` | `?workspace_id&limit=50&offset=0` | `[HistoryEntry]` |
| POST | `/api/history/{op_id}/undo` | — | `{ "restored":[path], "conflicts":[path] }` |
| GET | `/api/history/{op_id}/diff` | — | Diff payload (§4.8) |

`HistoryEntry = { op_id, run_id, thread_id, tool, tier, created_at, summary, files:[{ path, action:"modified|created|deleted|moved|overwritten", backup_path?, moved_to? }], undone:bool, undoable:bool }`

### 4.8 Preview / diff payloads

```json
{ "kind": "table",  "path": "...", "sheets": ["Sheet1"], "sheet": "Sheet1", "columns": ["A","B"], "rows": [[1,2]], "total_rows": 1200, "truncated": true }
{ "kind": "text",   "path": "...", "text": "...", "source": "digital|ocr|mixed", "pages": 5, "truncated": false }
{ "kind": "pdf",    "path": "...", "pages": 3, "thumbnails": ["data:image/png;base64,..."] }
{ "kind": "image",  "path": "...", "data_url": "data:image/png;base64,..." }
{ "kind": "email",  "subject": "...", "to": ["..."], "cc": [], "body_html": "...", "attachments": ["..."] }
{ "kind": "diff",   "format": "unified|table", "before": {...}, "after": {...}, "unified": "--- a\n+++ b\n..." }
{ "kind": "binary", "path": "...", "size_bytes": 123 }
```

Previews are capped at 200 table rows, 50 KB of text and 5 thumbnails.

---

## 5. Streaming protocol (SSE)

`Content-Type: text/event-stream`. Each event has the form `event: <type>\ndata: <json>\n\n`. Every `data` object includes `run_id`, `thread_id`, and `seq` (a counter that rises within the run). A comment heartbeat `: ping` is sent every 15 s.

| Event | Data | UI effect |
|---|---|---|
| `run.started` | `{ model, mode }` | spinner |
| `plan` | `{ steps:[{ id, title, status:"pending" }] }` | collapsible plan in the centre pane |
| `step.updated` | `{ step_id, status:"running\|done\|failed\|skipped" }` | plan check marks |
| `message.delta` | `{ text }` | streamed assistant text |
| `tool.call` | `{ call_id, tool, tier, args, summary }` | status badge "Running …" |
| `tool.progress` | `{ call_id, message, pct? }` | e.g. "OCR page 3/12" |
| `tool.result` | `{ call_id, ok, summary, preview?, op_id? }` | badge ✓/✗. `preview` goes to the right pane, `op_id` to the undo list |
| `approval.required` | `ApprovalPayload` | **blocking modal**. The stream then ends with `run.paused` |
| `run.paused` | `{ reason:"approval" }` | — |
| `message.final` | `{ text, outputs:[path] }` | final answer + output chips |
| `run.completed` | `{ usage? }` | — |
| `error` | `{ code, message, recoverable:bool }` | toast / inline error |

```json
ApprovalPayload = {
  "approval_id": "ap_1c9e",
  "tier": 3,
  "actions": [
    {
      "call_id": "call_7",
      "tool": "outlook_send_draft",
      "title": "Send email to finance@contoso.com",
      "risk": "send",
      "details": { "to": ["finance@contoso.com"], "subject": "Q3 totals", "attachments": ["C:\\...\\summary.pdf"] },
      "preview": { "kind": "email", "...": "..." },
      "editable_fields": ["to", "subject", "body"]
    }
  ]
}
```

**Planning:** the first model turn is asked for a short numbered plan, which goes into a `plan` event. With small local models the plan is advisory. Steps are matched to tool calls in order, and extra calls become extra steps.

---

## 6. Tool catalogue

All tools are Python functions with Pydantic argument models, registered in `tools/registry.py`. The JSON schema the LLM sees is generated from the Pydantic models. Every tool returns the same shape:

```json
{ "ok": true, "summary": "Read 3 sheets from budget.xlsx", "data": { ... }, "preview": { ... }, "op_id": "op_…" }
```

`data` is truncated to about 6 K tokens before it goes back to the model. The full result is kept for the UI.

**Path rule:** every `path`-like argument is either absolute or relative to the first workspace. It goes through `sandbox.resolve()` (§9.1) **before** any I/O.

### 6.1 Tier definitions

| Tier | Meaning | Behaviour |
|---|---|---|
| **1** | Read / search / extract / OCR. No side effects outside the workspace's temp area | Auto-run |
| **2** | Create a new file, or edit an existing file in place (non-destructive) | Back up first (§8), then run. Approval only if `hitl.tier2_requires_approval` |
| **3** | Delete, overwrite / replace, move out of place, send, permanently change mailbox | **Always** needs explicit approval. Backup is still taken when possible |

**Dynamic escalation:** `registry.classify(call)` works out the tier **per call**, not per tool. Examples: `write_text_file` to an existing path → Tier 3 (overwrite). `excel_write_table` to a new file → Tier 2, and with `if_exists="replace"` on an existing file → Tier 3. `move_path` whose destination exists → Tier 3. When one model turn contains calls of different tiers, the whole batch is handled at the highest tier.

### 6.2 Files & OneDrive — `tools/files.py`

| Tool | Tier | Args | Notes |
|---|---|---|---|
| `list_dir` | 1 | `path`, `recursive=false`, `pattern="*"`, `limit=200` | skips `.cowork_history` and hidden/system files |
| `search_files` | 1 | `root`, `name_glob?`, `content_query?`, `extensions?[]`, `modified_after?`, `limit=100` | content search covers txt/csv/md/json/xlsx (cell text)/pdf (text layer) |
| `read_text_file` | 1 | `path`, `max_chars=20000`, `encoding="auto"` | detects encoding (utf-8 → utf-8-sig → cp1252) |
| `file_info` | 1 | `path` | size, timestamps, type, OneDrive status (cloud-only placeholder or local) |
| `write_text_file` | 2 / **3 if exists** | `path`, `content`, `encoding="utf-8"` | |
| `create_folder` | 2 | `path` | |
| `copy_path` | 2 / 3 if dest exists | `src`, `dest` | |
| `move_path` | 2 / 3 if dest exists | `src`, `dest` | undo moves it back |
| `rename_path` | 2 | `path`, `new_name` | |
| `organize_files` | 2 | `root`, `rule: "by_extension\|by_month\|by_pattern"`, `pattern_map?{glob:folder}`, `dry_run=true` | the model is told to call it with `dry_run=true` first and show the plan |
| `delete_path` | **3** | `path` | `send2trash` only. Never `os.remove` / `shutil.rmtree` |
| `onedrive_locations` | 1 | — | `%OneDrive%`, `%OneDriveCommercial%`, `%OneDriveConsumer%`, plus registry `HKCU\Software\Microsoft\OneDrive\Accounts\*\UserFolder` |

**OneDrive "Files On-Demand":** a file with `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS` / `OFFLINE` is cloud-only. Reading it triggers a download, which fails when offline. Tools report `"cloud_only": true` and skip such files in bulk operations unless `include_cloud_only=true`.

### 6.3 Excel — `tools/excel.py`

| Tool | Tier | Args |
|---|---|---|
| `excel_inspect` | 1 | `path` → sheets, dimensions, header row guess, column dtypes, 10 preview rows, named tables, whether formulas are present |
| `excel_read_range` | 1 | `path`, `sheet`, `range?="A1:Z200"`, `header_row?` |
| `excel_query` | 1 | `path`, `sheet`, `ops: Op[]` → result rows (does not write) |
| `excel_transform` | 2 (new output) / 3 (`output_path == path` with `if_exists="replace"`) | `path`, `sheet`, `ops: Op[]`, `output_path`, `output_sheet`, `if_exists:"new_sheet\|replace_sheet\|replace"` |
| `excel_write_table` | 2 / 3 | `path`, `sheet`, `columns[]`, `rows[][]`, `if_exists`, `format: {autofit, freeze_header, number_formats?{col:fmt}, table_style?}` |
| `excel_update_cells` | 2 | `path`, `sheet`, `updates:[{cell:"B4", value}]` | refuses to overwrite a formula cell unless `allow_formula_overwrite=true` (then Tier 3) |
| `excel_merge_files` | 2 | `paths[]`, `sheet?`, `output_path`, `add_source_column=true` |

`Op` is a small, safe transformation language that the model fills in. **No `eval`, no pandas `query()` strings**:

```json
{ "op": "filter",   "column": "Status", "operator": "eq|ne|gt|gte|lt|lte|contains|in|isnull|notnull", "value": "Paid" }
{ "op": "select",   "columns": ["Date","Vendor","Amount"] }
{ "op": "rename",   "mapping": {"Amt": "Amount"} }
{ "op": "dropna",   "columns": ["Amount"] }
{ "op": "dedupe",   "columns": ["Invoice #"] }
{ "op": "trim" } { "op": "fix_types", "columns": {"Amount":"number","Date":"date"} }
{ "op": "sort",     "by": ["Date"], "ascending": true }
{ "op": "groupby",  "by": ["Vendor"], "agg": {"Amount": "sum|mean|count|min|max"} }
{ "op": "add_column","name": "Net", "expr": {"op":"sub","left":"Amount","right":"Tax"} }
{ "op": "merge",    "other_path": "...", "other_sheet": "...", "on": ["Vendor"], "how": "left|inner|outer" }
```

**Formula safety:** in-place edits go through `openpyxl` (`load_workbook(keep_vba=False)`) so other sheets, formulas, styles and defined names survive. pandas is used only to compute values and to write **new** sheets or files. `.xlsm` is opened read-only in v1. Values are written as values. Formulas are written only through `excel_update_cells` with values starting `=`.

### 6.4 PDF & OCR — `tools/pdf_ocr.py`

| Tool | Tier | Args / behaviour |
|---|---|---|
| `pdf_inspect` | 1 | `path` → pages, metadata, text chars per page, `scanned_pages:[n]`, encrypted? |
| `pdf_extract_text` | 1 | `path`, `pages?="1-5,8"`, `ocr:"auto\|force\|off"="auto"` → text per page with `source: digital\|ocr` |
| `pdf_extract_tables` | 1 | `path`, `pages?` → tables via `pdfplumber`, each `{page, columns, rows}`. Scanned pages use an OCR line-grid fallback (best effort) |
| `image_ocr` | 1 | `path` (`.png/.jpg/.jpeg/.tif/.tiff`, multi-frame TIFF supported) → text + boxes + confidence |
| `pdf_merge` | 2 | `paths[]`, `output_path` |
| `pdf_split` | 2 | `path`, `ranges:["1-3","4-"]`, `output_dir` |
| `pdf_create_report` | 2 | `output_path`, `title`, `blocks:[{type:"heading\|paragraph\|table\|bullets\|image", ...}]` → reportlab Platypus, A4/Letter based on locale |

**Scan detection:** a page is "scanned" when its PyMuPDF text layer has fewer than `ocr.min_chars_per_page` (default 25) non-whitespace characters **and** it contains at least one image covering 30% or more of the page area. Scanned pages are rendered with `page.get_pixmap(dpi=ocr.dpi)` (default 250, clamped to 200–300) and passed to `rapidocr_onnxruntime.RapidOCR()`. A `tool.progress` event is emitted per page. OCR text is cached in memory by `(path, mtime, page)` for the run.

### 6.5 Classic Outlook — `tools/outlook.py`

| Tool | Tier | Args |
|---|---|---|
| `outlook_status` | 1 | → `{available, reason?, profile?, default_store?}` |
| `outlook_list_folders` | 1 | `store?` |
| `outlook_search` | 1 | `folder="Inbox"`, `sender?`, `subject_contains?`, `body_contains?`, `received_after?`, `received_before?`, `unread_only?`, `has_attachments?`, `limit=25` → `[{entry_id, subject, sender, received, has_attachments, snippet}]` (uses DASL `Restrict`, never iterates the whole store) |
| `outlook_read` | 1 | `entry_id` → full body as plain text plus the attachment list |
| `outlook_save_attachments` | 2 | `entry_id`, `dest_dir` (sandboxed), `name_filter?` → saved paths. Name collision → `name (1).ext` |
| `outlook_create_draft` | 2 | `to[]`, `cc?[]`, `subject`, `body` (plain or simple HTML), `attachments?[]` (sandboxed) → `entry_id`. The draft is saved to **Drafts** and **not displayed or sent** |
| `outlook_move` | 3 | `entry_ids[]`, `dest_folder` (created if missing — create is Tier 2, the move itself is Tier 3) |
| `outlook_send_draft` | **3** | `entry_id` |

**Availability check:** `win32com.client.GetActiveObject` falls back to `Dispatch("Outlook.Application")`, then `GetNamespace("MAPI")`. Cases that give "unavailable" with a friendly reason: not Windows, `pywin32` missing, Outlook not installed (`CLSID` lookup fails), New Outlook only (`olk.exe` without the `Outlook.Application` ProgID), no profile, or an Outlook security prompt that times out. Outlook tools are removed from the LLM's tool list when they are unavailable.

Undo for Outlook: drafts → delete the draft. Moves → move back by `entry_id` (the new `EntryID` is recorded). Sent mail cannot be undone, and the approval modal says so.

---

## 7. Agent (LangGraph)

### 7.1 Graph

```
           ┌──────────┐
 START ───►│  agent   │──(no tool calls)──► END
           └────┬─────┘
                │ tool calls
                ▼
           ┌──────────┐   tier 1 ──► tools_t1 ─┐
           │ classify │── tier 2 ──► tools_t2 ─┼──► agent
           └──────────┘   tier 3 ──► tools_t3 ─┘
                              ▲ interrupt_before=["tools_t3"] (+ "tools_t2" if configured)
```

- **State:** `messages`, `plan`, `pending_calls` (classified), `run_id`, `workspace_ids`, `context_files`, `iteration`.
- **Checkpointer:** `langgraph.checkpoint.sqlite.SqliteSaver` on `checkpoints.db`, keyed by `thread_id`.
- **Compile:** `graph.compile(checkpointer=..., interrupt_before=["tools_t3"] + (["tools_t2"] if tier2_requires_approval else []))`.
- **Resume on approve:** `graph.update_state(config, {"pending_calls": edited_or_original})` then `graph.stream(None, config)`.
- **Resume on reject:** `update_state` with a `ToolMessage` for each call: `"User rejected this action: <comment>"`, routed `as_node="tools_t3"`, then stream. The agent continues and must not retry the same action.
- **Guards:** `max_tool_iterations` (default 15), cancel flag checked between nodes, 120 s timeout per tool (OCR: 30 s per page).

### 7.2 System prompt essentials

- Role: careful office assistant working inside the approved folders `<list>`. Today's date. OS = Windows.
- Rules: use tools and don't guess file contents. Write outputs to new files by default (`<name>_cleaned.xlsx`). Never claim to have sent email. Use `organize_files` with `dry_run` first. Keep the final answer short and list the output files.
- Small-model aids: no more than 3 tool calls per turn, the tool list trimmed by relevance when there are more than 20 tools, `/no_think` for Qwen3.

### 7.3 LLM router — `llm/router.py`

One `openai.OpenAI` client per mode:

| Mode | `base_url` | `api_key` | Model |
|---|---|---|---|
| local | `http://127.0.0.1:<Q>/v1` | `"sk-local"` | alias `local` (`--alias local`) |
| openai | `https://api.openai.com/v1` | DPAPI secret | `config.llm.cloud.models.openai` |
| anthropic | `https://api.anthropic.com/v1/` (OpenAI SDK compatibility endpoint) | DPAPI secret | `config.llm.cloud.models.anthropic` |
| openrouter | `https://openrouter.ai/api/v1` | DPAPI secret | `config.llm.cloud.models.openrouter` |

LangGraph gets `ChatOpenAI(base_url, api_key, model, streaming=True)` from `langchain-openai`. Fallback: if the model returns tool calls as JSON in plain text (common with small GGUF models), `router.parse_text_tool_calls()` recovers them from ```json blocks or from `<tool_call>` tags. **There is no silent fallback from local to cloud.** The user picks the mode explicitly.

### 7.4 llama-server manager — `llm/llama_manager.py`

- Binary lookup: `COWORK_LLAMA_BIN` env → `<resources>/bin/llama-server.exe` → `<repo>/resources/bin/llama-server(.exe)` → `PATH`. If none is found: **mock mode**, which serves a deterministic fake OpenAI endpoint in-process for tests and UI work. `/health` then reports `state:"mock"`.
- Command line: `llama-server --host 127.0.0.1 --port Q -m <model> --alias local --jinja -c <ctx> -t <threads> -ngl <gpu_layers> --no-webui` (plus `extra_args`). `--no-webui` is only added if `--help` lists it.
- Readiness: poll `GET /health` every 500 ms until it returns `200 {"status":"ok"}` (it gives 503 while loading). Timeout 180 s. stdout/stderr go to `llama.log`.
- Switching model: SIGTERM/`terminate()`, wait 10 s, kill, then start the new model. Requests that arrive in the meantime get `503 MODEL_NOT_READY`.
- Windows flags: `CREATE_NO_WINDOW`, assigned to a kill-on-close Job Object.

---

## 8. Backup & undo — `security/backup.py`

### 8.1 Rules

1. **Before** any Tier 2/3 tool modifies, overwrites, moves or deletes an existing file, `backup.snapshot(paths, op_id)` copies each file with `shutil.copy2` into `<workspace>/.cowork_history/`.
2. Created files are recorded as `created`. Undo sends them to the Recycle Bin. They are not hard-deleted.
3. Deletions use `send2trash`, **and** a copy is also kept in `.cowork_history`. The Recycle Bin can be emptied or bypassed (network/OneDrive), so this copy guarantees 1-click undo.
4. Directory operations: moves and renames are recorded as path mappings. Directory delete → zip snapshot when under 500 MB, otherwise Tier 3 with the warning "cannot be undone from history".
5. **Undo conflict check:** if the current file's mtime/sha256 differs from what was recorded *after* the op, the file was changed since. Undo then restores to `<name> (restored).ext` and reports a conflict instead of clobbering it.
6. **Retention:** 30 days or 2 GB per workspace, whichever comes first. Oldest entries are pruned at startup.

### 8.2 Schema (`cowork.db`)

```sql
CREATE TABLE operations (
  op_id TEXT PRIMARY KEY, run_id TEXT, thread_id TEXT, tool TEXT, tier INTEGER,
  summary TEXT, args_json TEXT, created_at TEXT, undone_at TEXT NULL, status TEXT -- ok|failed|undone
);
CREATE TABLE op_files (
  id INTEGER PRIMARY KEY, op_id TEXT REFERENCES operations(op_id),
  workspace_id TEXT, path TEXT, action TEXT, -- modified|created|deleted|moved|overwritten
  backup_path TEXT NULL, moved_to TEXT NULL,
  sha256_before TEXT NULL, sha256_after TEXT NULL, mtime_after REAL NULL
);
```

---

## 9. Security

### 9.1 Sandbox guard — `security/sandbox.py`

`resolve(path: str, *, must_exist=False, for_write=False) -> Path`:

1. Reject empty input, NUL bytes, `\\?\` and `\\.\` device prefixes, reserved names (`CON`, `PRN`, `AUX`, `NUL`, `COM1-9`, `LPT1-9`), and NTFS alternate data streams (a `:` after the drive letter).
2. Relative paths are joined to the default workspace. Expand `~` and env vars **only** for `%OneDrive*%` and `%USERPROFILE%`.
3. `Path.resolve(strict=False)`, which follows symlinks and junctions on the deepest existing ancestor. Compare with `os.path.normcase` on both sides (case-insensitive on Windows).
4. Allowed if the result equals a resolved workspace root or `is_relative_to` one. **The workspace roots themselves are resolved too**, so a workspace that is a junction still works.
5. Writes into `.cowork_history` by tools are blocked. Only `backup.py` writes there.
6. Raises `SandboxViolation(path, reason)`, which maps to the `SANDBOX_VIOLATION` error and is returned to the model as a tool error.

UNC paths (`\\server\share`) are allowed only if they are themselves inside an approved workspace that is a UNC root.

### 9.2 Prompt-injection posture

File and email contents are untrusted. Tool results are wrapped as data. The safeguards that matter are tiering and the sandbox, not the prompt: whatever a document says, the model cannot read outside workspaces, and it cannot delete, overwrite or send without the modal.

### 9.3 Network

The backend makes outbound requests only to: Hugging Face (model downloads, on user action), the configured cloud LLM endpoint (online mode only), and nothing else. There is no telemetry. In local mode the CSP of the Electron renderer allows only `self` and `http://127.0.0.1:*`.

### 9.4 Secrets

API keys are encrypted with Windows DPAPI (`win32crypt.CryptProtectData`, current-user scope) and stored base64 in `config.json` under `secrets.<provider>`. In dev on non-Windows they are kept in plaintext with a logged warning. Keys are never returned by the API and never written to logs (a log filter redacts `sk-…`).

### 9.5 Electron hardening

`contextIsolation: true`, `nodeIntegration: false`, `sandbox: true`, a preload exposing a minimal typed `window.cowork` API, `setWindowOpenHandler` → deny, external links open in the default browser only for `https:`.

---

## 10. Frontend (Electron + React)

### 10.1 Structure

```
frontend/
├── electron/          main.ts, preload.ts, backend.ts (sidecar spawn), ipc.ts
├── src/
│   ├── api/           client.ts (fetch + token), sse.ts (POST-SSE reader via fetch streams)
│   ├── state/         zustand stores: session, workspaces, chat, approvals, history, settings
│   ├── components/
│   │   ├── layout/    ThreePane.tsx
│   │   ├── left/      WorkspaceTree, ContextPills, DropZone
│   │   ├── center/    ChatView, MessageBubble, PlanPanel, ToolBadge, ApprovalModal
│   │   ├── right/     PreviewPane (Table|Text|Pdf|Image|Email|Diff), HistoryList
│   │   ├── onboarding/ Wizard (Workspaces → Outlook → Model)
│   │   └── settings/  SettingsDrawer (Mode, Keys, Models, Workspaces, Safety)
│   └── main.tsx, App.tsx
├── electron-builder.yml
└── vite.config.ts     (vite-plugin-electron)
```

`/api/chat/stream` is a POST, so the renderer reads SSE through `fetch()` + `ReadableStream` with a small parser instead of `EventSource`. That also lets it send the token header. The model-download progress stream uses the same parser.

### 10.2 Electron ↔ renderer IPC (`window.cowork`)

| Method | Returns |
|---|---|
| `getBackend()` | `{ baseUrl, token }` |
| `pickFolder()` / `pickFiles(filters)` | `string[]` |
| `revealInExplorer(path)` / `openPath(path)` | `void` |
| `getAppInfo()` | `{ version, isPackaged, userDataDir }` |
| `onBackendStatus(cb)` | unsubscribe fn (`starting\|ready\|crashed`) |

### 10.3 UX rules

- The approval modal cannot be dismissed with Esc or a backdrop click. It must be Approve or Reject. It shows a red risk label (`delete`, `overwrite`, `send`), the exact paths or recipients, and a preview. For Tier 3, Approve is the secondary button style and Reject is the default focus.
- The Undo history shows a human summary for each op, plus a Restore button and a diff link.
- Crash recovery: if the backend exits, show a banner and auto-restart up to 3 times.

---

## 11. Packaging (Windows)

### 11.1 PyInstaller (`backend/backend.spec`, `--onedir`)

- Entry `backend/main.py`, output name `cowork-backend`, `console=False`.
- `collect_all`: `rapidocr_onnxruntime` (ONNX models + `config.yaml`), `onnxruntime`, `langgraph`, `langchain_core`, `langchain_openai`, `tiktoken_ext` (+ the `tiktoken` encodings cache is pre-fetched at build time and bundled, because tiktoken downloads otherwise), `reportlab` (fonts), `pdfplumber`, `pdfminer`.
- Hidden imports: `win32com`, `win32com.client`, `pythoncom`, `pywintypes`, `win32timezone`, `uvicorn.logging`, `uvicorn.loops.auto`, `uvicorn.protocols.http.auto`, `uvicorn.protocols.websockets.auto`, `uvicorn.lifespan.on`.
- Smoke test after build: `dist\cowork-backend\cowork-backend.exe --self-test`, which imports every tool module, OCRs a bundled 1-line PNG, opens a generated xlsx and pdf, and exits 0.

### 11.2 llama.cpp sidecar

- Source: the `ggml-org/llama.cpp` GitHub release, asset `llama-<tag>-bin-win-cpu-x64.zip` (default) or `llama-<tag>-bin-win-vulkan-x64.zip` (`-Variant vulkan`). The build script pins `LLAMA_TAG` and the SHA-256 of the zip.
- Extract `llama-server.exe` + all `*.dll` into `resources/bin/`. Include the llama.cpp `LICENSE` in `resources/bin/LICENSE-llama.cpp.txt`.

### 11.3 Electron Builder (`frontend/electron-builder.yml`)

```yaml
appId: com.coworkdesktop.app
productName: CoworkDesktop
directories: { output: ../release }
files: [dist/**, dist-electron/**, package.json]
extraResources:
  - { from: ../backend/dist/cowork-backend, to: backend }
  - { from: ../resources/bin, to: bin, filter: ["**/*", "!.gitkeep"] }
win:
  target: [{ target: nsis, arch: [x64] }, { target: dir, arch: [x64] }]
nsis:
  oneClick: false
  perMachine: false
  allowToChangeInstallationDirectory: true
  createDesktopShortcut: true
  include: build/installer.nsh   # creates %APPDATA%\CoworkDesktop\models, optional bundled model copy
asar: true
asarUnpack: []
```

Output: `release/CoworkDesktop-Setup-<version>.exe` and `release/win-unpacked/` (portable folder).

### 11.4 Air-gapped install

Put `CoworkDesktop-Setup-x.y.z.exe` and `models\qwen2.5-3b-instruct-q4_k_m.gguf` next to each other on a USB drive or share. On first run the onboarding wizard looks for `*.gguf` in a `models` folder next to the installer path recorded by NSIS, and in `%APPDATA%\CoworkDesktop\models`. **Import** copies the file. Alternatively, `scripts/build_windows.ps1 -BundleModel <path>` bakes a model into the installer, which is then about 2.5 GB.

### 11.5 Build script — `scripts/build_windows.ps1`

Steps: check prerequisites (Python 3.11, Node 20+, git) → create `backend/.venv` → `pip install -r requirements.txt pyinstaller` → `pytest -q` → fetch and verify llama.cpp → `pyinstaller backend.spec` → `--self-test` → `npm ci && npm run build` → `electron-builder --win` → print the artifact paths and SHA-256. Switches: `-SkipTests`, `-Variant cpu|vulkan`, `-BundleModel <path>`, `-Sign` (uses `CSC_LINK`/`CSC_KEY_PASSWORD`).

**Code signing** is strongly recommended for GTM: unsigned installers trigger SmartScreen. The build supports signing but does not require it.

---

## 12. Testing strategy

| Layer | Tooling | Runs on |
|---|---|---|
| Sandbox, backup/undo, router, Excel, PDF, OCR, agent HITL | `pytest` (+ `pytest-asyncio`), fixtures generate xlsx/pdf/png at runtime | Linux CI + Windows |
| Outlook | `pytest -m windows_outlook` with a real profile. Mocked COM in CI | Windows only |
| Agent | Scripted fake LLM (`FakeListChatModel` / mock llama) driving deterministic tool calls through interrupt → approve/reject → resume | Linux CI |
| Frontend | `tsc --noEmit`, `vite build`, Vitest for the SSE parser and stores | CI |
| Packaged app | `--self-test` on the frozen backend. Manual smoke checklist in `docs/RELEASE_CHECKLIST.md` | Windows |

## 13. Phase plan & exit criteria

| Phase | Deliverable | Exit check |
|---|---|---|
| 1 | Monorepo layout, SPEC, README, .gitignore | `tree`, docs reviewed |
| 2 | FastAPI core, llama manager (+mock), router, models API, sandbox, backup/undo | `cd backend && pytest -q` green. `python main.py --port 8765` → `/health` |
| 3 | Tools + LangGraph agent + SSE | `pytest -q` incl. Excel, OCR, HITL interrupt/resume |
| 4 | Electron + React UI, wizard, settings, approval modal | `cd frontend && npm run build`. The dev app talks to the backend |
| 5 | PyInstaller spec, electron-builder, `build_windows.ps1` | dry-run of configs. On Windows: `.\scripts\build_windows.ps1` → `release\*.exe` |

## 14. Third-party licences

llama.cpp (MIT), Qwen models (Apache-2.0 — the user downloads them, they are not redistributed unless `-BundleModel` is used), PyMuPDF (**AGPL-3.0** — commercial distribution needs an Artifex licence or AGPL compliance; **flagged for GTM legal review**), pdfplumber (MIT), reportlab (BSD), openpyxl (MIT), pandas (BSD), rapidocr-onnxruntime (Apache-2.0), onnxruntime (MIT), pywin32 (PSF), send2trash (BSD), FastAPI (MIT), LangGraph (MIT), Electron (MIT). `THIRD_PARTY_NOTICES.md` is generated in Phase 5.
