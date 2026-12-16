# Release checklist (Windows)

Fill in during Phase 5. Run on a clean Windows 10 VM and a clean Windows 11 VM with no Python or Node installed.

- [ ] Installer runs without admin rights; shortcut created
- [ ] First run: wizard detects OneDrive; Outlook status correct (installed / not installed / New Outlook only)
- [ ] Model import from USB works offline; one-click download works online
- [ ] `llama-server.exe` starts, and is gone from Task Manager after quitting (and after killing the app)
- [ ] Tier 1/2/3 flows: Excel clean, scanned-PDF OCR, draft email, delete → approval modal → Recycle Bin
- [ ] Undo restores the edited file; conflict path produces "(restored)" copy
- [ ] Path outside workspace is refused
- [ ] Uninstall leaves `%APPDATA%\StarDesk\models` intact (user data)
- [ ] Installer signed; SmartScreen check

## Visual mode (v2.10 / v2.10.1) — run at 100 %, 125 % and 150 % display scaling, and with a second monitor

- [ ] Chat: 🖱️ Visual on shows the ⓘ banner; "open <portal> and fill in …" opens a visible Edge window with the gold ring before each click
- [ ] Desktop app (e.g. Notepad): the mouse glides to the right control and clicks it at every scaling level and on the second monitor
- [ ] Badge "Star Desk is controlling the mouse — press Esc twice to stop." appears while it works and goes away after
- [ ] Esc twice stops a running web run and a running desktop run; mouse into a screen corner stops a desktop run
- [ ] Web-only run: the badge's Stop button stops it. Desktop run: the badge has no Stop button and clicks go through it
- [ ] A Submit / Pay / Send / Delete click shows the approval card first
- [ ] Save as flow → Visual flow with the typed values as inputs; Highlight-only dry run clicks nothing; "run the … flow" replays it with no AI
- [ ] Settings → Visual mode: slow motion, browser path, Forget portal sign-ins; policy `AllowVisualMode = 0` locks it off
