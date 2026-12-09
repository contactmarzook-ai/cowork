# Star Desk release notes (v1.5 → v2.8)

Star Desk is an offline AI coworker for Windows. Every version below was built from the owner's request in `docs/roadmap/`, specified in `SPEC.md`, tested (backend pytest + ruff, frontend tsc + vitest + build, `--self-test` of the source and the frozen backend, Electron checks in light and dark) and built on CI (Linux tests and the Windows installer) before the next one started. Commit ids are the version's main commit.

| Version | Commit | Highlights |
|---|---|---|
| v1.5 Core Completeness | bfdba8a | Schedules (weekday/weekly/monthly/cron; Tier 3 steps pause for approval; missed runs are marked, not run late), system tray with Pause Schedules, screenshot paste into chat and Quick-Prompt. |
| v1.6 Heavy Document Scale & Brand Polish | 5706174 | Batch folder processing (one row per file + Status/Error, Stop keeps finished rows), local document search across large folders, Brand Kit (Word letterhead, PowerPoint master, PDF logo, email signature). |
| v1.7 Trust & Audio | fed713e | Sensitive-data guard for online models (PAN, Aadhaar, passport, card, IFSC, account numbers; Ask / Mask / Send), offline audio transcription and meeting-recording → minutes skill. |
| v1.8 Hot Folders, Document Diff, Role Packs & Prompt Gallery | 2fc33cc | Hot folders run a skill on each new file, contract/document compare, Role Packs (export/import skills, Brand Kit templates and a memory starter as one `.stardesk-pack`; packs with programs are refused), Prompt Gallery. |
| v1.9 Observability, Audit Logs & Self-Diagnostics | b2f6db4 | Append-only audit log (filter, search, CSV/JSON export, 90-day keep), diagnostics page, one-click repair, support bundle with redaction. |
| Icon: golden sparkle | b93fd00 | Four-pointed golden sparkle on every icon size, tray, installer, header and pill. |
| v1.10 Live Meeting Recorder & Auto-MoM | 88c79e1 | Record Teams/Meet/Zoom (mic + loopback, no drivers), offline transcription with [Me]/[Others], branded Word minutes and an Outlook draft. |
| v1.11 Deterministic Flows & Low-RAM | 4cbaf32 | Save a chat as a flow and replay it exactly without the AI; step editor, dry run, review checkpoints; the local model is unloaded after 5 idle minutes to save memory. |
| v1.11 Startup splash | 77e4b81 | Splash with progress steps, slow-first-start hint, Try again / Open log / Quit on failure. |
| v1.11 Minimalist look | b302b75 | Whole-app restyle, light and dark, behaviour unchanged. |
| v1.12 Email triggers | 9935151 | "Email from X with an Excel attachment → run skill Y" in Classic Outlook, event-driven. |
| v2.0 Plan → do → check | a4a4600 | Checklist plans, per-step self-check and one retry, Deliverables panel, whole-task preview. |
| v2.1 Sandboxed code runner & rich documents | c133b89 | Python in a locked-down sandbox (no network, Job Object, Low integrity), Excel charts and pivots, Word review with tracked changes, process isolation. |
| v2.2 Projects, voice dictation, first run | fc6a727 | Projects with instructions, files and suggested memories; offline voice dictation; guided first task. |
| v2.3 Opt-in connected features | 266b755 | In online mode only, each switched on separately: web access, Microsoft 365 / Google Drive, remote MCP plug-ins, parallel helpers. |
| v2.4 Enterprise deployment & quality set | 0a042a1 | Per-machine MSI, Group Policy (ADMX/ADML, locked settings shown in the UI), Ed25519-signed offline `.sdupdate` packages, 53-task quality set with JSON/HTML reports, model recommendation by RAM. |
| v2.5 Team reporting | aa21533 | Each PC posts job results (scheduled skills, hot folders, email triggers, flows, ▶ Run) to a Teams channel; chats are never reported. Workflow (Adaptive Card) or legacy webhook URLs, offline outbox with retry/backoff, file names hidden on request, admin policies (TeamReporting, TeamsWebhookUrl, TeamReportLabel, TeamReportHideFileNames). |
| v2.7 Teams chat, desktop apps, regulator web, online code help | a8eb174 | Chat with Star Desk from a Teams chat (Graph polling of one chosen chat; approve/reject by reply; masked replies; audited). Drive desktop apps through Windows UI Automation (every action asks; password fields, sign-in prompts, terminals and password managers blocked). Regulator presets (SEBI, RBI, NSE, BSE, MCA, IRDAI, PFRDA, e-Gazette, PIB), tables to Excel/CSV, circular downloads, robots.txt and pacing, Google Programmable Search / Brave API, web in offline mode. Online code help through the official API (only column names and types sent; code runs in the local sandbox) instead of automating the ChatGPT website. Five new Group Policies. |
| v2.6 Earth-glow logo | 333c990 | The front star stays a golden sun; the star behind glows blue, green and violet like the Earth from space. Every icon size, tray, installer, splash, header, Quick-Prompt and pill; separate small-size layout so both stars read at 16 px in light and dark. |
| v2.8 Web toggle and answer length | f6a7700 | 🌐 Web pill under the chat box (off by default): web tools are offered and allowed only when it is on, also across approvals. Short · Normal · Deep dive switch: concise replies, the default medium length, or detailed and precise answers with sources, figures and caveats (more room for the answer and a lower temperature). Same options in the Quick-Prompt bar; `web:` / `deep:` / `short:` prefixes in Teams chat. |

## Upgrading
- Per-user installer or per-machine MSI (`msiexec /i StarDesk-<version>.msi /qn`); settings, chats, skills, flows and audit logs in `%APPDATA%\StarDesk` are kept.
- Offline PCs: import a signed `.sdupdate` in Settings → Updates (or place it in the policy update folder).
- See `docs/deployment.md` for Group Policy and Teams reporting setup.
