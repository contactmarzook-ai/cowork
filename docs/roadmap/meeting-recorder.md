# Live Meeting Recorder & Auto-MoM (after the icon item)

Inspection result (made while v1.7 CI ran, commit 5f55191): **not implemented.** There is no WASAPI loopback or microphone
capture anywhere, no `/api/meetings/*` routes, no recording UI in `Pill.tsx` / `QuickPrompt.tsx`, and nothing in SPEC.md.
What exists and should be reused: v1.7 file-based `audio_transcribe` (`backend/tools/audio.py`, faster-whisper CPU int8 +
`vad_filter`, progress, transcript cache), Whisper model management (`backend/llm/speech_models.py`, Settings → Local models →
Speech-to-text, `av==18.1.1` already pinned), and the built-in skill **Meeting Recording → Minutes & Outlook Draft**.

Owner's request, word for word:

---

After completing all tasks. First, inspect the Star Desk repository (`backend/tools/`, `backend/core/`, `frontend/src/Pill.tsx`, `frontend/src/QuickPrompt.tsx`, and `SPEC.md`) to check whether **live meeting recording & transcription** (for Google Meet in the browser, Microsoft Teams desktop app, or any call via the floating pill) is already implemented.

- **If it is already fully implemented:** Report the existing files, endpoints, and how to test it, and stop.
- **If it is missing or only file-based audio transcription exists:** Update `SPEC.md` and build **Live Meeting Recorder & Auto-MoM** as follows:

## 1. Dual-Channel Windows Audio Capture (`backend/core/meeting_recorder.py`)
- Add `PyAudioWPatch` to `backend/requirements.txt` (Windows-only marker `; sys_platform == "win32"`) and `backend/backend.spec` so it works with zero virtual audio drivers.
- Capture two synchronized local `.wav` streams in `%APPDATA%\StarDesk\recordings\<session_id>\`:
  1. **System Audio (`others.wav`):** Uses `pyaudiowpatch`'s `get_default_wasapi_loopback()` to capture Google Meet (browser), MS Teams, or Zoom audio from speakers/Bluetooth headphones.
  2. **Microphone (`me.wav`):** Captures the user's default mic in parallel.
- Support a clean dev/CI mock mode (`COWORK_DEMO_AUDIO=1` or non-Windows fallback) that generates short silent/sample `.wav` files for testing.
- Keep CPU usage minimal during the call (record to disk only; transcribe after Stop by default so Teams/Meet + local LLM don't compete for CPU on 8–16 GB laptops).

## 2. Offline Transcription & Speaker-Labeled Merge (`backend/tools/audio.py`)
- Reuse existing `faster-whisper` (CPU `int8`, `vad_filter=True`) if already present from v1.7; otherwise add it with a downloadable `base.en` / `small.en` model in Settings → Models. (Note: pin a compatible `av` version if needed for `faster-whisper`.)
- Transcribe `me.wav` and `others.wav` separately, then merge segments by timestamp into a single clean transcript labeled **`[Me]`** and **`[Others]`**, streaming progress via SSE (`tool.progress`).
- Save `transcript.md` into the recording folder (or selected workspace) and optionally delete raw `.wav` files after transcription based on a Settings toggle.

## 3. Floating Pill & Quick-Prompt Integration (`/frontend`)
- **Floating Pill (`Pill.tsx`):**
  - Add a compact **Record Meeting** button / right-click menu item (and configurable hotkey, e.g., `Ctrl+Shift+R`).
  - Show a brief first-time consent reminder (*"Notify participants before recording"*).
  - While recording, switch the floating **★** pill into a visible **red pulsing timer (`● 04:12`)** with a 1-click **Stop & Summarize** action.
- **Auto-MoM Pipeline (On Stop):**
  - Automatically opens a new thread in Star Desk (or runs the built-in **Meeting Recording → Minutes & Outlook Draft** skill), displays the `[Me]` / `[Others]` transcript preview in the Right Pane, and uses the active LLM to generate:
    1. Structured **Minutes of Meeting (MoM)**: attendees/context, key decisions, action items with owners & deadlines.
    2. Formatted **Word `.docx`** (using Brand Kit letterhead if configured, Tier 2).
    3. **Classic Outlook Draft** email with the summary and `.docx` attached (Tier 2; never auto-sent without Tier 3 approval).

## 4. Backend API Routes (`backend/api/app.py`)
- `GET /api/meetings/devices` — list detected mic & WASAPI loopback output devices.
- `POST /api/meetings/start` — start dual-channel recording, returns `{ session_id, started_at }`.
- `POST /api/meetings/stop` — stop recording, flush `.wav` files, and return `{ session_id, duration_sec, files }`.
- `GET /api/meetings/status` — current recording state (`idle|recording|transcribing`) and elapsed seconds.

## 5. Verification
- Write `pytest` tests (with mocked `PyAudioWPatch` and `faster-whisper`) verifying dual-channel timestamp merging (`[Me]` / `[Others]`), clean stop/flush, and MoM skill handoff.
- Update `python main.py --self-test` and `backend/backend.spec`.

Inspect the repo first, report what exists, and implement any missing parts.
