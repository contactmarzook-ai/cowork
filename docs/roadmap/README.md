# Star Desk roadmap (queued work)

Each file is the owner's request for one version, kept word for word. The versions are built **one at a time, in this order**,
each in its own work session. The next session is scheduled only after the previous version is committed, pushed and green on CI.

| Version | File | Status |
|---|---|---|
| v1.5 Core Completeness | [v1.5.md](v1.5.md) | done (bfdba8a) |
| v1.6 Heavy Document Scale & Brand Polish | [v1.6.md](v1.6.md) | done (5706174) |
| v1.7 Trust & Audio | [v1.7.md](v1.7.md) | done (fed713e) |
| v1.8 Hot Folders, Document Diff, Role Packs & Prompt Gallery | [v1.8.md](v1.8.md) | done (2fc33cc) |
| v1.9 Observability, Audit Logs & Self-Diagnostics | [v1.9.md](v1.9.md) | done (b2f6db4) |
| Icon: golden glowing sparkle star (after v1.9) | [icon.md](icon.md) | done (b93fd00) |
| Live Meeting Recorder & Auto-MoM (after the icon) | [meeting-recorder.md](meeting-recorder.md) | done (88c79e1) |
| Deterministic Flows, Step-Flow Editor, HITL Checkpoints & Low-RAM (after the meeting recorder; stop with test results) | [flows.md](flows.md) | done (4cbaf32) |
| Startup splash screen & slow-start handling (after Flows) | [splash.md](splash.md) | done (77e4b81) |
| Minimalist app theme: whole-app restyle, functions unchanged (after the splash screen) | [theme.md](theme.md) | done (b302b75) |
| Outlook event-driven triggers: "email from X with an Excel attachment → run skill Y" (after the theme) | [outlook-triggers.md](outlook-triggers.md) | done (9935151) |
| v2.0 Smarter multi-step work: plan → do → check, Deliverables panel, whole-task preview (after the Outlook triggers) | [v2.0.md](v2.0.md) | done (a4a4600) |
| v2.1 Sandboxed code runner, process isolation, rich documents (charts, pivots, Word review) | [v2.1.md](v2.1.md) | done (c133b89) |
| v2.2 Projects, voice dictation, first-run experience | [v2.2.md](v2.2.md) | done (fc6a727) |
| v2.3 Opt-in connected features: remote MCP + Microsoft 365/Google connectors, web access, parallel helpers | [v2.3.md](v2.3.md) | done (266b755) |
| v2.4 Enterprise deployment (MSI, Group Policy, offline updates) and the quality test set | [v2.4.md](v2.4.md) | done (0a042a1) |
| Teams job reporting: every deployed PC posts job results (success / failure + reason) to a Teams channel; chats never (after v2.4) | [teams-reporting.md](teams-reporting.md) | done (aa21533) |
| Logo: front star stays golden (sun), the star behind becomes an Earth-from-space glow of blue, violet and green | [logo-earth.md](logo-earth.md) | done (333c990) |
| Final full report (release notes for everything above) | [../RELEASE_NOTES.md](../RELEASE_NOTES.md) | done (333c990) |
| Screenshots of every page, light and dark (last) | [screenshots.md](screenshots.md) | done |
| v2.7 Teams chat, desktop app control, regulator web scraping, online code help | [v2.7.md](v2.7.md) | done (a8eb174) |
| v2.8 Web toggle and Short / Normal / Deep dive answers | [v2.8.md](v2.8.md) | done (f6a7700) |
| v2.9 Licensing (PyMuPDF → pypdfium2), 8 GB speed, copy-first file safety, hardware guide | [v2.9.md](v2.9.md) | done (cae447e) |
| v2.10 Prompt / voice-driven Visual Flows (Playwright, pywinauto, double-Esc) | [v2.10.md](v2.10.md) | done (b2b3594) |
| v2.10.1 Visual hardening: settings, policy, badge Stop, typed inputs, no unattended visual runs, e2e (feature freeze after this) | [v2.10.1.md](v2.10.1.md) | done (this release) |

When a version ships, its row becomes `done (<commit>)`.
