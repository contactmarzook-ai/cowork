# Release checklist (Windows)

Fill in during Phase 5. Run on a clean Windows 10 VM and a clean Windows 11 VM with no Python or Node installed.

- [ ] Installer runs without admin rights; shortcut created
- [ ] First run: wizard detects OneDrive; Outlook status correct (installed / not installed / New Outlook only)
- [ ] Model import from USB works offline; one-click download works online
- [ ] `llama-server.exe` starts, and is gone from Task Manager after quitting (and after killing the app)
- [ ] Tier 1/2/3 flows: Excel clean, scanned-PDF OCR, draft email, delete → approval modal → Recycle Bin
- [ ] Undo restores the edited file; conflict path produces "(restored)" copy
- [ ] Path outside workspace is refused
- [ ] Uninstall leaves `%APPDATA%\CoworkDesktop\models` intact (user data)
- [ ] Installer signed; SmartScreen check
