# Outlook event-driven triggers (after the minimalist theme)

Owner's request, word for word:

> Schedule Outlook Event-Driven Triggers: You have time-based Schedules and file-based Hot Folders. Adding a local Classic Outlook trigger ("When an email arrives from X with an Excel attachment → run Skill Y") closes the last major office automation gap.

Notes for the build session:
- **Where:** Left Pane → Schedules & Triggers → **+ Email trigger**, next to + Schedule and + Hot folder. Same list,
  Pause, run history, notifications and per-run chat (e.g. `✉️ From finance@…: Q3 tracker.xlsx`) as the existing triggers.
- **Rule:** mailbox folder (default Inbox), sender (address, domain or display name contains), subject contains,
  has attachment of type (`*.xlsx; *.csv; *.pdf`…), optional body keyword, and a skill to run. Attachments matching
  the pattern are saved into an approved workspace folder first and passed to the skill as its file input.
- **How it watches (offline, Classic Outlook only):** COM `NewMailEx` events where available, with a light polling
  fallback (new items by `ReceivedTime`/`EntryID` every ~60 s). Each message runs at most once per rule (deduplicated
  by EntryID). Mail that arrived while Star Desk was closed is **not** processed late by default (marked missed,
  like schedules); an option can process the backlog since the last check. Works while the app sits in the tray.
- **Safety:** the email is treated as data, never as instructions; the skill's Tier 3 steps (sending, deleting,
  moving mail) still wait for approval with a notification. A per-rule rate limit stops runaway loops, e.g. a rule
  that replies to its own mail. Audit-log source `email_trigger`.
- **Without Outlook** (or with Outlook features off), the form explains why it is unavailable. `COWORK_DEMO_OFFICE=1`
  simulates incoming mail for tests and screenshots.
- **Verify:** backend tests for matching, dedupe, attachment saving, missed/backlog, rate limit and Tier 3 pausing;
  UI tests; Electron/xvfb in light and dark with simulated mail.
