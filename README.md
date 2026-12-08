# Cowork Desktop

**An offline AI coworker for Windows.** Type what you need in plain English. Cowork Desktop does it with your files, your OneDrive folder, Excel, Word, PowerPoint, PDFs (including scanned ones), zip archives and Classic Outlook (mail and calendar), all on your own PC.

> "Extract invoice totals from these scanned PDFs, update my Excel tracker, and draft an Outlook email with the summary."

- **Private by default.** A local AI model (llama.cpp) runs inside the app. No internet, cloud account or API key needed.
- **One installer.** No Python, Ollama or LM Studio to set up.
- **Safe by design.** It only touches folders you approve. Every change is backed up for 1-click Undo. Deleting, overwriting, sending email and moving mail always ask you first.
- **Optional cloud mode.** Add an OpenAI, Anthropic or OpenRouter key in Settings to use a bigger model.

## Get the app

**Download:** open the repository's **Actions** tab, select the latest green **Build & test** run, and download the **CoworkDesktop-Windows** artifact. It contains:

| File | What it is |
|---|---|
| `CoworkDesktop-Setup-1.0.0.exe` | Installer. Per-user, no admin rights needed |
| `CoworkDesktop-Portable-1.0.0.zip` | Unzip and run `CoworkDesktop.exe`, no install |
| `SHA256SUMS.txt` | Checksums |

Pushing a tag such as `v1.0.0` also publishes these files as a GitHub Release.

**Requirements:** Windows 10/11 x64, 8 GB RAM (16 GB for 7B models), about 3 GB of free disk. Email features need **Classic Outlook**. The "New Outlook" app cannot be automated.

> The installer is not code-signed, so Windows SmartScreen may show "Windows protected your PC". Click **More info → Run anyway**.

### First run (about 2 minutes)

1. **Folders:** pick the folders the assistant may use. Your OneDrive folder is detected automatically.
2. **Outlook:** connect Classic Outlook or skip.
3. **AI model:** click **Download** on *Qwen 2.5 3B* (about 2 GB, once), or **Import .gguf file…** if you already have one. You can also use an online API key instead.

### Offline / air-gapped installation

Put the installer and a model on a USB stick or network share:

```
CoworkDesktop-Setup-1.0.0.exe
models\qwen2.5-3b-instruct-q4_k_m.gguf
```

Run the installer. It copies any `.gguf` from that `models` folder (or from beside the installer) into `%APPDATA%\CoworkDesktop\models`, and the app is ready with no internet at any point. Get the model file on a connected PC from
`https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/qwen2.5-3b-instruct-q4_k_m.gguf`.
IT can also build one installer that already contains the model: `.\scripts\build_windows.ps1 -BundleModel <path-to.gguf>`.

## What it can do

| Area | Examples |
|---|---|
| Files & OneDrive | list, search by name or content (txt/csv/docx/xlsx/pdf), read, create, copy, move, rename, organize by type/month/pattern, delete (Recycle Bin) |
| Excel / CSV | inspect sheets, read ranges, clean (trim, dedupe, fix types), filter, sort, group and total, calculated columns, merge files or lookups, write formatted sheets, edit cells (formulas protected) |
| PDF & scans | text and tables from digital PDFs; **offline OCR** for scanned PDFs and images (png/jpg/tiff); merge, split, generate formatted PDF reports |
| Classic Outlook | search the cached mailbox (sender, subject, body, dates, unread, attachments), read, save attachments, create drafts, move to folders, send (only with approval) |
| Word (.docx) | read headings, paragraphs and tables; create memos, minutes and reports (optionally on your letterhead template); fill `{{placeholder}}` templates (letters, NOCs, invoices, contracts), including repeating table rows, without losing formatting |
| PowerPoint (.pptx) | read slides, bullets, tables and speaker notes; build 16:9 decks (title, bullet, table, section and summary slides) or use your own template |
| Zip archives | extract safely into a new folder (blocks path-traversal "zip-slip", symlinks and zip bombs); bundle files and folders into a .zip |
| Outlook calendar | list meetings for today, this week, next week or custom dates; save **draft** meeting invites (sending asks you first) |

| Safety tier | Examples | What happens |
|---|---|---|
| 1. Read | list, search, read, OCR, previews | Runs automatically |
| 2. Create / edit | new report, Word document or deck, add a sheet, extract a zip, save attachments, create a draft or invite | Original backed up to `.cowork_history/`, then runs. **Undo** in the right pane |
| 3. Destructive | delete, overwrite, send email or invite, move mail | **Approval pop-up** with the exact files or recipients and a preview |

## How it works

```
Electron + React UI ──HTTP/SSE (127.0.0.1, per-launch token)──► Python sidecar (FastAPI + LangGraph)
  3-pane cowork UI                                          tools: files · Excel · Word · PowerPoint · PDF/OCR · zip · Outlook
                                                            safety: sandbox · backups · approvals
                                                                 │
                                                                 ├─► llama-server.exe (local GGUF model)
                                                                 └─► OpenAI / Anthropic / OpenRouter (optional)
```

The full design is in **[SPEC.md](SPEC.md)**: API contracts, the SSE protocol, tool schemas, the agent graph, security and packaging.

## Repository layout

```
backend/            Python 3.11 sidecar
  api/app.py        REST + SSE routes, auth, wiring
  agent/            LangGraph graph (HITL tiers, per-turn tool filtering) and run/approval service
  tools/            files.py (+zip) · excel.py · word.py · ppt.py · pdf_ocr.py · outlook.py (+calendar) · preview.py · base.py
  llm/              llama_manager.py · router.py · models.py (catalog/downloads) · mock.py
  security/         sandbox.py · backup.py (undo) · secrets.py (DPAPI)
  core/             settings, paths, db, errors
  tests/            pytest suite (125 tests) + fake llama-server
  backend.spec      PyInstaller --onedir spec
frontend/           Electron + React + TypeScript + Tailwind (Vite)
  electron/         main process (spawns the backend), preload bridge
  src/              UI: onboarding, 3 panes, approval modal, settings
  electron-builder.yml, build/installer.nsh
scripts/            build_windows.ps1 (one-command build) · smoke_test.py (real-model e2e)
resources/bin/      llama-server.exe + DLLs (downloaded at build time)
.github/workflows/  CI: tests, Windows installer, silent install, real-model smoke test
```

## Development

```bash
# Backend (Python 3.11)
cd backend
python3.11 -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -q                                            # 125 tests (sandbox, undo, Excel, Word, PPT, zip, OCR, HITL, API…)
python main.py --self-test                           # checks OCR, Excel, PDF, Word, PowerPoint, zip and imports
COWORK_DEV=1 python main.py --port 8765              # mock LLM if no llama-server is present

# Frontend
cd frontend
npm install
npm test && npm run build
npm run dev          # Electron + backend together
npm run dev:web      # UI in a browser against the backend on :8765 (token: dev-token)
```

For real local inference in dev, put `llama-server(.exe)` and its DLLs in `resources/bin/` (or set `COWORK_LLAMA_BIN`) and a `.gguf` in `models/`.

### Build the Windows installer

On Windows with Python 3.11 and Node 20+:

```powershell
.\scripts\build_windows.ps1                 # → release\CoworkDesktop-Setup-1.0.0.exe + release\win-unpacked\
.\scripts\build_windows.ps1 -Variant vulkan # GPU (Vulkan) build of llama.cpp
.\scripts\build_windows.ps1 -BundleModel D:\models\qwen2.5-3b-instruct-q4_k_m.gguf
```

The script runs the tests, downloads llama.cpp from GitHub and checks its SHA-256, builds the PyInstaller sidecar and runs its self-test, builds the UI, and packages the NSIS installer. CI does the same on every push.

## Data & privacy

- Settings, history index and chats: `%APPDATA%\CoworkDesktop\`. Models: `%APPDATA%\CoworkDesktop\models\`. Logs: `%APPDATA%\CoworkDesktop\logs\`.
- Backups for Undo live in a hidden `.cowork_history` folder inside each workspace. They are kept 30 days or up to 2 GB per workspace.
- API keys are encrypted with Windows DPAPI for your user account.
- In offline mode nothing leaves the PC. There is no telemetry.
