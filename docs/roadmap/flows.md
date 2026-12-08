# Deterministic Saved Flows, Step-Flow Editor, Custom HITL Checkpoints & Low-RAM Background (after the meeting recorder)

Owner's request, kept word for word. It was received while v1.8 was being finished and begins "After completing all", so it is
queued after the Live Meeting Recorder & Auto-MoM and before the final report. When it is built, stop afterwards with the test results.

Note: `audit_log` (named in §1) arrives with v1.9 (Observability, Audit Logs & Self-Diagnostics), which is built first.

---

After completing all do this : We are adding **Deterministic Saved Flows, Visual Step-Flow Editing, Custom User HITL Checkpoints, and Low-RAM Background Optimization** to Star Desk. Update `SPEC.md` first, then implement and verify with `pytest` and `python main.py --self-test`.

## 1. Deterministic Saved Flows (`backend/core/flows.py` + `backend/agent/flow_runner.py`)
- Add a **Flow** concept (`%APPDATA%\StarDesk\flows\*.json`) separate from free-form Markdown Skills:
  - A Flow stores an ordered list of exact tool calls: `{ id, name, description, inputs: [{ name, type, default }], steps: [{ id, tool, args, require_approval: bool, continue_on_error: bool, enabled: bool }] }`.
  - Arguments support `{{input.<name>}}` and `{{steps.<step_id>.<field>}}` variable substitution.
- **"Save Run as Reusable Flow":** Add an endpoint (`POST /api/flows/from-thread/{thread_id}`) and UI button on completed chats that extracts the successful tool calls from the thread, parameterizes file/folder paths as inputs, and saves a deterministic Flow.
- **Zero-LLM Execution:** `flow_runner.py` executes Flow steps directly through the existing Python tool registry (`files`, `excel`, `word`, `ppt`, `pdf_ocr`, `outlook`, `office_live`, `mcp`) **without calling the LLM**—unless a step is explicitly an `llm_prompt` step (e.g., summarize/draft). This makes recurring tasks fast, repeatable, and free of LLM re-generation.
- Keep normal safety intact: every step still runs through `sandbox.resolve()`, creates Undo backups, logs to `audit_log`, and enforces Tier 3 approvals.

## 2. Editable Step-Flow UI & Custom HITL Checkpoints (`/frontend`)
- **Step-Flow Editor:** Add a **Flows** section in the Left Pane. Clicking a Flow opens a clean vertical card editor in the Center Pane showing each step in sequence:
  - Reorder steps (up/down), enable/disable a step, edit step parameters, delete a step, or add a step (`+ Add Step`, including an explicit **`Pause for Human Review`** step).
  - **Custom HITL Toggle:** Every step card has a **"Pause for approval"** (`require_approval`) switch. When enabled, `flow_runner.py` pauses right before that step (even if it is Tier 1 or Tier 2), shows the live preview/args in the existing Approval Modal, and waits for the user to **Approve**, **Edit Args & Continue**, or **Stop**.
  - Support **Dry Run** (validates inputs/paths and previews what each step will touch without writing) and **Run Flow** (streams the same SSE `plan`, `step.updated`, `tool.result`, and `approval.required` events).

## 3. Low-RAM / Low-CPU Background Optimization (`backend/llm/llama_manager.py` & `backend/tools/`)
- **LLM Idle Auto-Unload:**
  - Add `llm.local.idle_unload_minutes` to `config.json` (default `5`; `0` = stay loaded) and a toggle in Settings → Engine.
  - When no inference has occurred for `idle_unload_minutes`, cleanly stop `llama-server.exe` (releasing 2–5 GB of RAM) and set LLM state to `sleeping` (distinct from `error`).
  - On the next chat message, Quick-Prompt, or scheduled AI step, automatically respawn `llama-server.exe` (streaming a `"Waking up local AI model…"` status event) before running inference.
  - Note: Pure deterministic Flows (with no `llm_prompt` steps) must execute **without waking `llama-server.exe`**, keeping background RAM minimal.
- **Lazy-Load & Unload Heavy Tool Models:**
  - Ensure RapidOCR, `faster-whisper`, and RAG embedding models are lazily initialized on first tool call (never at app startup) and released (`del` + `gc.collect()`) after 5 minutes of tool inactivity.
- **Electron Tray Memory Trim:**
  - When minimized to System Tray, throttle any non-essential renderer polling intervals so background CPU stays near 0%.

## 4. Verification
- Write `pytest` tests covering:
  1. Saving a thread as a Flow and replaying it deterministically with **0 LLM calls**.
  2. Custom `require_approval: true` on a Tier 1/2 step pausing and resuming cleanly.
  3. Idle auto-unload stopping the fake `llama-server` after timeout and auto-waking it on the next request.
- Update `python main.py --self-test`.

Implement this now and pause with test results.
