# Cowork Desktop

**An offline AI coworker for Windows.** Type what you need in plain English. Cowork Desktop then works on your files, your OneDrive folder, Excel, PDFs (including scanned ones) and Classic Outlook, all on your own PC.

> "Extract invoice totals from these scanned PDFs, update my Excel tracker, and draft an Outlook email with the summary."

- **Private by default.** A local AI model runs inside the app. No internet, cloud account or API key needed.
- **One installer.** No Python, Ollama or LM Studio to set up.
- **Safe by design.** It only works in folders you approve. Every edit is backed up so you can undo it in one click. Deleting, overwriting and sending always ask you first.
- **Optional cloud mode.** Add an OpenAI, Anthropic or OpenRouter key in Settings if you want a larger model.

> **Status:** Phase 1 of 5 is complete (architecture and repo layout). See [Roadmap](#roadmap).

---

## How it works

```
Electron UI (React)  ──HTTP/SSE──►  Python backend (FastAPI + LangGraph)  ──►  llama-server.exe (local model)
   3-pane cowork UI                  tools: files · Excel · PDF/OCR · Outlook        or a cloud API (optional)
                                     safety: sandbox · backups · approvals
```

| Safety tier | Examples | What happens |
|---|---|---|
| 1 — Read | list, search, read, OCR, inspect Excel | Runs automatically |
| 2 — Create / edit | new report, add a column, save attachments, create a draft | Original is backed up to `.cowork_history/`, then the action runs. 1-click Undo |
| 3 — Destructive | delete, overwrite, send email, move mail | **You approve in a pop-up** that shows exactly what will happen |

Deleted files go to the Recycle Bin and are never permanently deleted.

The full technical design is in **[SPEC.md](SPEC.md)**: API contracts, tool schemas, the agent graph and the packaging layout.

## Repository layout

```
.
├── backend/          Python 3.11 FastAPI + LangGraph sidecar
│   ├── llm/          llama-server lifecycle, local/cloud router, model catalog
│   ├── security/     workspace sandbox, backup/undo, secret storage
│   ├── tools/        files/OneDrive, Excel, PDF+OCR, Outlook
│   ├── agent/        LangGraph graph with human-in-the-loop checkpoints
│   ├── api/          REST + SSE routes
│   └── tests/
├── frontend/         Electron + React + TypeScript + Tailwind (Vite)
├── resources/bin/    llama-server.exe + DLLs (fetched at build time, git-ignored)
├── models/           .gguf models for dev (git-ignored)
├── scripts/          build_windows.ps1 and dev helpers
├── docs/             release checklist, ADRs
└── SPEC.md
```

## For end users

1. Run `CoworkDesktop-Setup-<version>.exe`. No admin rights are needed.
2. The first-run wizard will:
   - find your OneDrive folder and let you choose which folders the assistant may use;
   - check whether Classic Outlook is available (you can skip this);
   - set up the AI model: one-click download (~2 GB), import a `.gguf` file you already have, or enter a cloud API key.
3. Start asking. Drag files into the left pane to give the assistant context.

**Requirements:** Windows 10/11 x64, 8 GB RAM (16 GB recommended for 7B models), about 3 GB of free disk.

### Offline / air-gapped installation

Copy these two files to a USB drive or network share:

```
CoworkDesktop-Setup-1.0.0.exe
models\qwen2.5-3b-instruct-q4_k_m.gguf
```

Install, then pick **Import model file** in the wizard and select the `.gguf`. No internet is needed at any point. IT teams can also build an installer that already contains the model with `build_windows.ps1 -BundleModel <path>` (SPEC §11.4).

## For developers

> Dev commands are added as each phase lands. The target workflow:

```bash
# Backend (Phase 2+)
cd backend
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -q
COWORK_DEV=1 python main.py --port 8765           # mock LLM if no llama-server is present

# Frontend (Phase 4+)
cd frontend && npm install && npm run dev

# Windows installer (Phase 5), from PowerShell
.\scripts\build_windows.ps1                        # → release\CoworkDesktop-Setup-<ver>.exe
```

For real local inference in dev, put `llama-server(.exe)` in `resources/bin/` (or set `COWORK_LLAMA_BIN`) and a `.gguf` in `models/`.

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Repo layout, SPEC, README | ✅ Done |
| 2 | Backend core: FastAPI, llama-server manager, LLM router, model manager, sandbox, backup/undo | ⏳ Next |
| 3 | Tools (Files, Excel, PDF+OCR, Outlook) + LangGraph agent with approvals + SSE | — |
| 4 | Electron + React 3-pane UI, onboarding wizard, settings, approval modal | — |
| 5 | PyInstaller `--onedir`, electron-builder NSIS, `build_windows.ps1` | — |

## Known go-to-market considerations

- **PyMuPDF is AGPL-3.0.** Selling the app commercially needs either an Artifex commercial licence or AGPL compliance. Review this before release (SPEC §14).
- **Code signing.** Unsigned installers trigger Windows SmartScreen warnings. The build script supports signing (SPEC §11.5).
- **New Outlook is not supported.** Classic Outlook (COM) is required for email features. New Outlook needs Microsoft Graph, which is planned for v2.

## License

To be decided by the product owner before the first release. Third-party licences are listed in SPEC §14.
