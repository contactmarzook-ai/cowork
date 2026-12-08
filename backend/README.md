# backend/

FastAPI + LangGraph sidecar (Python 3.11). Layout and contracts: [SPEC.md](../SPEC.md) §2, §4–§9.

| Package | Purpose | Phase |
|---|---|---|
| `llm/` | `llama_manager.py`, `router.py`, `models.py`, `catalog.json` | 2 |
| `security/` | `sandbox.py`, `backup.py`, `secrets.py` | 2 |
| `api/` | FastAPI routers (system, onboarding, workspaces, settings, models, chat, history) | 2–3 |
| `tools/` | `files.py`, `excel.py`, `pdf_ocr.py`, `outlook.py`, `registry.py` | 3 |
| `agent/` | `graph.py` (LangGraph + SQLite checkpointer + HITL), `prompts.py` | 3 |
| `tests/` | pytest suite | 2–3 |

Entry point: `main.py`, frozen by `backend.spec` into `cowork-backend.exe` (Phase 5).
