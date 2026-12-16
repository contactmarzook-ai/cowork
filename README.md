<img src="frontend/build/icon.png" width="96" alt="Star Desk icon: golden sun star with an Earth-glow star behind" align="right" />

# Star Desk

<sub>formerly Cowork Desktop</sub>

**An offline AI coworker for Windows.** Type what you need in plain English. Star Desk does it with your files, your OneDrive folder, Excel, Word, PowerPoint, PDFs (including scanned ones), zip archives and Classic Outlook (mail and calendar), all on your own PC.

> "Extract invoice totals from these scanned PDFs, update my Excel tracker, and draft an Outlook email with the summary."

- **Private by default.** A local AI model (llama.cpp) runs inside the app. No internet, cloud account or API key needed.
- **One installer.** No Python, Ollama or LM Studio to set up.
- **Safe by design.** It only touches folders you approve. Every change is backed up for 1-click Undo. Deleting, overwriting, sending email and moving mail always ask you first.
- **Optional cloud mode.** Add an OpenAI, Anthropic or OpenRouter key in Settings to use a bigger model.
- **Live Office companion (v1.3).** Press **Ctrl+Shift+Space** anywhere to edit the Excel workbook, PowerPoint slide, Word document or Outlook email that is open right now.
- **External tools via MCP (v1.2).** Plug in local MCP servers. Their tools ask for approval unless you lower their tier.

![Star Desk demo: scanned invoices → Excel tracker → Outlook draft, with a Tier 3 approval and Undo History](demo/stardesk-demo.gif)

<sub>48-second demo ([1080p MP4](demo/stardesk-demo.mp4)), recorded with `npm run record-demo` (see [Demo recording](#demo-recording)).</sub>

## Get the app

What changed in each version: [release notes](docs/RELEASE_NOTES.md).

**Download:** open the repository's **Actions** tab, select the latest green **Build & test** run, and download the **StarDesk-Windows** artifact. It contains:

| File | What it is |
|---|---|
| `StarDesk-Setup-2.10.1.exe` | Installer. Per-user, no admin rights needed. Installs to `%LOCALAPPDATA%\Programs\StarDesk` |
| `StarDesk-Portable-2.10.1.zip` | Unzip and run `StarDesk.exe`, no install |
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
StarDesk-Setup-2.10.1.exe
models\qwen2.5-3b-instruct-q4_k_m.gguf
```

Run the installer. It copies any `.gguf` from that `models` folder (or from beside the installer) into `%APPDATA%\StarDesk\models`, and the app is ready with no internet at any point. Get the model file on a connected PC from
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
| **Live Office** (v1.3) | see what is open in Excel / PowerPoint / Word / Outlook; edit the **open** workbook (values, formulas, formatting, highlight rows, total row, new sheet), slide (title, bullets, notes, new slide, tidy fonts), document (formatted text or a table at the cursor) or email being written. Changes appear immediately and are never saved unless you approve a Save |
| **Skills / playbooks** (v1.1) | reusable step-by-step recipes with inputs. Five built-ins (Invoice PDFs → Excel tracker, meeting notes → action items + email draft, monthly folder cleanup, Excel clean + summary, weekly status deck); click to run, edit the Markdown, **+ New**, or **Save as skill** after any successful chat. Typing a trigger phrase suggests the matching skill |
| **Workspace memory** (v1.1) | a short note per workspace (Memory tab) that the assistant reads at the start of every chat: names, formats, where files go. Up to 4 KB saved, the first 1 KB is used; it never overrides an approval |
| **MCP servers** (v1.2) | any local stdio MCP server listed in `%APPDATA%\StarDesk\mcp_servers.json` (Settings → External tools). Default Tier 3; per-tool tiers; arguments validated; output treated as data |

| Safety tier | Examples | What happens |
|---|---|---|
| 1. Read | list, search, read, OCR, previews | Runs automatically |
| 2. Create / edit | new report, Word document or deck, add a sheet, extract a zip, save attachments, create a draft or invite | Original backed up (`%APPDATA%\StarDesk\history\`), then runs. **Undo** in the right pane |
| 3. Destructive | delete, overwrite, send email or invite, move mail, **overwrite formulas or clear cells in an open workbook, save an open file**, MCP tools by default | **Approval pop-up** with the exact files or recipients and a preview |

### Live Office: Quick-Prompt bar

Press **Ctrl+Shift+Space** (configurable in Settings → Live Office) to open a small always-on-top bar. It shows what is live, e.g. **Live: Q3_Tracker.xlsx (Sheet1)**. Type a request ("add a Gap column and highlight overdue rows") and watch the steps; Tier 3 steps get an inline **Approve** button; **Expand in Full App** opens the same chat in the main window; **Esc** hides it. An optional floating ★ button appears in the screen corner while an Office file is open. In the main window, the **Live Office** chip under the message box sends the open file as context.

Undo for live edits: Star Desk snapshots the file before each edit (`%APPDATA%\StarDesk\live_snapshots`, kept 30 days). **Undo** restores the snapshot as a new file named `<name> (before Star Desk).xlsx` next to the original; the open document is never touched. Word, PowerPoint and Outlook also keep their own **Ctrl+Z**. Excel clears its undo list when another program edits a workbook, so use Star Desk's Undo there.

| Quick-Prompt bar | Inline Tier 3 approval | MCP + Live Office settings |
|---|---|---|
| ![](docs/screenshots/15-quick-prompt-live-badge.png) | ![](docs/screenshots/16-quick-prompt-tier3-inline-approval.png) | ![](docs/screenshots/19-settings-live-office-and-mcp.png) |

### Skills, memory and dark mode

Skills live as Markdown files in `%APPDATA%\StarDesk\skills\` (YAML header: `name`, `description`, `triggers`, `inputs`, `steps`; text below is extra guidance). A run opens its own chat titled **▶ name**, and every step still goes through the normal approval tiers and Undo. Built-ins you edit or delete stay that way after updates; **Restore default** brings one back. The header has a theme button (🖥️ follow Windows → ☀️ light → 🌙 dark), also in Settings → Appearance; the choice applies to the Quick-Prompt bar and pill too.

| Skills + trigger suggestion | Skill run (inputs) | Save a chat as a skill |
|---|---|---|
| ![](docs/screenshots/21-skills-list-and-suggestion.png) | ![](docs/screenshots/22-skill-run-form.png) | ![](docs/screenshots/24-save-run-as-skill.png) |
| **Workspace memory** | **Dark mode** | **Dark mode: Settings → Appearance** |
| ![](docs/screenshots/25-workspace-memory.png) | ![](docs/screenshots/26-dark-mode-main.png) | ![](docs/screenshots/28-dark-mode-settings.png) |

### Schedules, system tray and screenshot paste (v1.5)

Run any skill on a schedule from the left pane: **Every weekday at 09:00**, **Every Friday at 17:00**, **Daily at 18:00**, **Monthly on the 1st at 09:00**, or your own 5-field cron. Routine steps (Tier 1/2) run on their own; anything risky (Tier 3: deleting, sending email) pauses the run, shows a Windows notification and waits for you in the chat. Runs that fall due while the PC is off are marked **missed** rather than run late. While any schedule is enabled, closing the window keeps Star Desk in the system tray (Settings → Background & tray); the tray menu has **Open**, **Quick-Prompt**, **Pause Schedules** and **Quit**. Paste a screenshot with **Ctrl+V** into the chat box or the Quick-Prompt bar and it becomes a context chip the assistant can read (OCR). Chats can be searched (titles and message text) and pinned.

| New schedule | Schedules + chat search & pin | Settings → Background & tray |
|---|---|---|
| ![](docs/screenshots/31-schedule-form.png) | ![](docs/screenshots/34-chat-search-pin.png) | ![](docs/screenshots/35-settings-tray.png) |

### Many files, document search and your Brand Kit (v1.6)

- **Batch folder processing:** "Extract invoice number, date, vendor and total from every PDF in Invoices into a table." The assistant reads each file in turn, asks the model one short question per file (so small local models with an 8K context can handle 50+ files), and writes one row per file plus a **Status / Error** column to Excel or CSV. You see "Processing file 4/22…" as it goes. A bad file is noted in its row and the batch carries on. **Stop** keeps the rows already done.
- **Semantic search:** hover a folder → 🔍 **Index workspace** (or Settings → Semantic search). Then ask "which contracts mention a termination notice?". Answers cite the file and page, slide or sheet. Everything is indexed and searched on this PC with an ONNX embedding model shipped in the installer; only changed files are re-read.
- **Brand Kit** (Settings): a Word letterhead, a PowerPoint master deck, a logo for PDF reports and an email signature, applied automatically to new documents, decks, reports and Outlook drafts.

| Folder indexed (left pane) | Settings → Semantic search | Settings → Brand Kit |
|---|---|---|
| ![](docs/screenshots/41-left-pane-indexed.png) | ![](docs/screenshots/42-settings-search.png) | ![](docs/screenshots/43-settings-brand-kit.png) |

### Privacy guard for online models and meeting recordings (v1.7)

- **Sensitive data guard (online mode only):** before anything goes to OpenAI, Anthropic or OpenRouter, Star Desk checks your message, attached-file summaries and every tool result on this PC. It looks for PAN, Aadhaar (Verhoeff-checked), passport, card (Luhn-checked), IFSC and bank account numbers, and optionally personal e-mail addresses and phone numbers. **Ask me** (the default) pauses with a small dialog: **Mask & Send**, **Send Anyway** or **Cancel**. **Mask automatically** swaps values for placeholders like `[PAN_1]`. The online model only sees the placeholder; your answer, and any file or draft it writes, still shows the real value. Offline mode needs none of this and skips it.
- **Meeting recordings → minutes:** "Transcribe standup.m4a and list the action items". `.mp3`, `.wav`, `.m4a` and `.ogg` files are transcribed **on this PC** with a small Whisper model, with timestamps and a progress bar. Download the model once (about 145 MB) in Settings → Local models → Speech-to-text, or import its folder from a USB stick. The new built-in skill **Meeting Recording → Minutes & Outlook Draft** goes from recording to branded minutes (.docx) and an unsent follow-up email in one go.

| Sensitive data found (online mode) | Settings → Privacy | Settings → Speech-to-text |
|---|---|---|
| ![](docs/screenshots/44-pii-review.png) | ![](docs/screenshots/45-settings-privacy.png) | ![](docs/screenshots/46-settings-speech.png) |

### Hot folders, contract compare, Role Packs and the Prompt Gallery (v1.8)

- **Hot folders:** Left Pane → Schedules & Triggers → **+ Hot folder**. Choose a folder inside an approved workspace, a pattern (`*.pdf; *.xlsx`) and a skill, e.g. *Invoice PDFs → Excel Tracker*. Each new file that lands there runs the skill once, on its own chat (`📂 Invoices: INV-0042.pdf`). Lock files, temp files and half-finished downloads are skipped. Star Desk waits until the file has stopped changing and is unlocked. Tier 3 steps still wait for your approval, with a notification. **Pause** also pauses hot folders.
- **Compare two contracts:** "Compare MSA_v1.docx with MSA_v2.docx and save a redline". You get a side-by-side view in the preview pane: changed words struck through in red and underlined in green, clause numbers and headings shown, unchanged text folded away. Star Desk also writes a **redline .docx** (in your Brand Kit letterhead) or a **variance .xlsx** (Clause | Change Type | Old | New). Works with .docx, PDF and text files.
- **Role Packs:** Settings → Skills & Templates → **Export Role Pack…** bundles chosen skills, your Brand Kit templates and a memory starter into one `.stardesk-pack` file. **Import Role Pack…** shows what's inside (new or existing skills, templates, memory) before anything is installed. Packs containing programs or scripts, or files trying to escape their folder, are refused.
- **Prompt Gallery and ↻ Refresh:** a new chat shows 12 ready prompts in four groups (Excel, Documents & PDFs, Email & Meetings, Presentations & Files). Clicking one fills the box and selects the first `[placeholder]` so you can type straight over it. A report, deck, workbook or PDF that Star Desk made shows **↻ Refresh** in the preview. It runs the same request again on the current files and replaces the old version, after your approval.

| Prompt Gallery | Compare two contracts (side by side + redline) | Hot folder form (dark) |
|---|---|---|
| ![](docs/screenshots/47-prompt-gallery.png) | ![](docs/screenshots/50-compare-documents.png) | ![](docs/screenshots/48-hot-folder-form-dark.png) |

| Schedules & Triggers + ↻ Refresh run | Import a Role Pack | Compare (dark) |
|---|---|---|
| ![](docs/screenshots/49-schedules-triggers-refresh.png) | ![](docs/screenshots/51-role-pack-import.png) | ![](docs/screenshots/50-compare-documents-dark.png) |

### Audit log, diagnostics and one-click repair (v1.9)

- **Audit log:** Settings → Audit Log → **Open audit log**. Every tool the assistant ran is listed: when, from where (chat, Quick-Prompt, skill, schedule, hot folder, MCP), the files it touched, its safety tier, whether you approved, edited or rejected it, the result and how long it took. Privacy-guard decisions are listed too. Filter by date, source, tool, tier or result, search the text, and **Export CSV / JSON**. Entries can't be changed afterwards; they are kept 90 days by default (Settings → Audit Log → Keep for).
- **Run Inspector:** click any row to see the whole run: model, total and model time, tokens in / out, speed, tool calls and retries, peak memory, and a step-by-step timeline with each tool's result and error code.
- **Diagnostics & Repair:** Settings → Diagnostics & Repair shows live speed, memory and uptime, then runs seven health checks in under 3 seconds: local AI engine, model fits in memory, model files, databases & runs, approved folders, Classic Outlook, disk space & backups. Problems come with a one-click fix: **Restart engine**, **Remove leftovers** (unfinished downloads), **Unlock runs** (runs stuck after a crash), **Use less memory** (smaller context) and **Clean old backups**.
- **Support bundle:** **Export Support Bundle (.zip)** gathers the checks, system info, settings and recent logs for IT. API keys are removed; user names, e-mail addresses and ID numbers are masked. No documents are included.
- Logs are also written as JSON lines (`logs\backend.jsonl`, 5 files × 5 MB) with the run, chat, tool, time taken and error code on each line.

| Audit log | Run Inspector (dark) | Diagnostics & Repair (dark) |
|---|---|---|
| ![](docs/screenshots/53-audit-log.png) | ![](docs/screenshots/54-run-inspector-dark.png) | ![](docs/screenshots/55-diagnostics-dark.png) |

### Record a meeting → minutes (v1.10)

Click **Record meeting** in the header (or press **Ctrl+Alt+R**, use the tray menu, or right-click the floating button) during a Teams, Google Meet or Zoom call. Star Desk records your microphone and the meeting sound on this PC — no extra drivers — and the floating button turns into a red timer. Click it to **Stop & Summarize**: the call is transcribed offline with **[Me]** / **[Others]** labels, then the minutes skill writes a branded Word document (decisions, action items with owners and dates) into *Meeting minutes* in your folder and creates an Outlook draft with it attached. Nothing is sent without your approval and nothing is uploaded. Always tell participants before recording; Star Desk reminds you the first time. Settings → **Meeting recorder** shows the detected devices and recent recordings, and can delete the audio once it is transcribed.

| Recording (header) | Floating button while recording | Stop & Summarize → minutes | Settings → Meeting recorder (dark) |
|---|---|---|---|
| ![](docs/screenshots/70-record-header.png) | ![](docs/screenshots/71-pill-recording.png) | ![](docs/screenshots/72-auto-mom.png) | ![](docs/screenshots/73-settings-meeting-recorder-dark.png) |

### Flows: replay a task exactly, without the AI (v1.11)

When a chat has done something you will need again, click **⛓️ Save as flow** under the answer. Star Desk saves the exact actions it took (read this file, fill that sheet, write the report…) as a **flow** in the left pane. The folders it used become inputs, so the same flow can be pointed at next month's folder. Running a flow does not ask the AI again: every step runs exactly as saved, in seconds, with the same approvals, undo and audit log as a chat.

- **Edit the steps** as cards: drag them up or down, switch them off, change their settings, delete them, or **+ Add step** from every available action. Add an **Ask the AI** step where you do want a summary or draft; it is the only step that uses the model.
- **Checkpoints:** tick **Pause for approval** on any step, or add **Pause for human review**. The flow stops there and asks you to **Approve**, **Edit arguments** and continue, or **Stop**. Deleting, overwriting and sending always ask, as in chat.
- **Dry run** checks every step without changing anything; **Run flow** shows each step's progress and result, and says *No AI was used*.

**Uses less memory:** after 5 idle minutes the local AI model is unloaded and the header shows *Model asleep*. It wakes automatically on your next request ("Waking up local AI model…" — a few seconds), or never, for flows without an AI step. The OCR, speech and search engines are released the same way, and the window checks the engine status less often while it sits in the tray. Change or turn this off in Settings → Local models → **Free memory when idle**.

| Flow editor | Checkpoint: approve, edit or stop | Finished flow (dark) | Free memory when idle (dark) |
|---|---|---|---|
| ![](docs/screenshots/80-flow-editor.png) | ![](docs/screenshots/81-flow-approval.png) | ![](docs/screenshots/82-flow-finished-dark.png) | ![](docs/screenshots/83-settings-idle-unload-dark.png) |

### Startup screen (v1.11)

Star Desk now opens with a small startup screen straight away instead of an empty window. It shows the gold star, the version and a progress bar with what is happening (starting the engine, loading tools, opening your folders, starting schedules), then the main window appears when everything is ready. The first start after installing or updating can be slow while Windows checks the files; the screen says so, and you can keep waiting. If the engine cannot start, it says why and offers **Try again**, **Open log** and **Quit**. Starting with Windows (in the tray) shows no startup screen.

| Starting | Starting (dark) | Slow first start | Could not start (dark) |
|---|---|---|---|
| ![](docs/screenshots/90-splash.png) | ![](docs/screenshots/90-splash-dark.png) | ![](docs/screenshots/91-splash-slow.png) | ![](docs/screenshots/92-splash-error-dark.png) |

### Web toggle and answer length (v2.8)

Under the chat box, **🌐 Web** decides whether the assistant may search and read web sites for your message. It is
off by default: then no site is searched, scraped or downloaded, even if the request mentions the web. Next to it,
choose how long the answer should be:

- **Short**: the answer in a few lines.
- **Normal**: medium length, the default.
- **Deep dive**: a detailed and precise answer, with the summary first, every figure and date, the sources it used
  (file, sheet, page, circular number), and caveats. The local model gets more room and answers with less
  randomness.

From Teams, start a request with `web:`, `deep:` or `short:` (for example `web deep: latest SEBI circulars on mutual
funds`).

### Your original files stay safe, faster on 8 GB laptops (v2.9)

- **Work on a copy.** Before Star Desk changes an Excel, Word or PDF file that already exists, the approval card
  asks how: **Work on a copy** (the default) makes `Budget_StarDesk_Copy.xlsx` next to `Budget.xlsx` and edits only
  the copy; **Modify original** edits the file itself (a backup is kept, so Undo still works). When it is done you
  see "Completed on copy — your original file is untouched." Star Desk remembers your answer for that file in that
  chat. Requests from Teams, schedules and watched folders always work on a copy.
- **What your PC can do.** Click ⓘ in the header, in Settings → Local models or during setup. It shows your memory,
  processor cores and graphics card, and what to expect: an 8 GB laptop handles Flows, Excel cleanup, digital PDFs,
  Outlook drafts and saved desktop steps well but is slower on heavy scanned invoices and free web browsing; 16 GB
  handles multi-step plans and contract comparisons; Cloud Mode with the privacy guard is best for messy scans and
  unfamiliar web sites or apps.
- **Faster.** The local model uses flash attention and a smaller memory cache, runs at lower priority so Excel and
  Outlook stay responsive, reuses its work between messages, and starts faster. Answers stream smoothly.
- **Licences.** PDFs are handled by PDFium and pypdf. `LICENSE.txt` and `THIRD_PARTY_NOTICES.md` are installed
  next to `StarDesk.exe`.

| Chat box options | Deep dive answer (dark) |
|---|---|
| ![](docs/screenshots/190-chat-options.png) | ![](docs/screenshots/191-deep-dive-dark.png) |

### Visual Flows: let Star Desk click through a portal or an app while you watch (v2.10)

- **Ask, watch, save.** Turn on 🖱️ **Visual** under the chat box and type or say what to do, for example "open the
  vendor portal, fill in this month's invoice and stop before submitting". Star Desk opens a visible Microsoft Edge
  window (or a desktop app), shows a glowing ring where it is about to click, and finds buttons and fields by the
  page's own structure or the Windows accessibility tree — never by guessing pixels.
- **Replay with no AI.** When it worked, choose **Save as flow**: the exact buttons and fields it used are saved.
  Run it again with a click, or type or say "run the vendor invoice flow" — no model is used, so it is fast.
- **Check first.** In a Visual flow, **🔍 Highlight-only dry run** outlines each button and moves the mouse there
  without clicking or typing.
- **You stay in control.** Submit, File, Pay, Delete and Send always ask first. While Star Desk controls the mouse
  a small badge says so; **press Esc twice** (or push the mouse into a screen corner) to stop at once. Star Desk never
  types passwords: sign in yourself in the window it opens. Desktop apps also need Settings → Desktop apps.
- **What to expect.** Visual mode is slower than Background flows on 8 GB PCs and may pause on unexpected pop-ups;
  it is best for repeatable tasks saved as a flow.
- **Settings → Visual mode (v2.10.1).** Switch Visual mode off, pick the slow motion and the browser, or forget the
  portal sign-ins. What you typed in a Visual flow becomes an input you can change on the next run. During web runs
  the badge also has a **Stop** button. Visual mode never runs from schedules, watched folders, email triggers or
  Teams. IT can lock it off with the `AllowVisualMode` policy.

### Chat from Teams, drive desktop apps, regulator web sources, online code help (v2.7)

- **Chat with Star Desk from Teams.** Send a request from a Teams chat (also from your phone) and get the answer
  there. Reply `approve` or `reject` when it asks first; `status`, `new`, `stop` and `help` work too. Only your own
  messages in the one chat you choose are read, and ID numbers are masked in replies. Settings → **Teams chat**.
- **Drive any desktop app.** The assistant reads a window's buttons, fields and lists (Windows UI Automation) and
  clicks or types into them, for example Tally or a line-of-business app without an API. Every action asks first,
  and password fields, sign-in prompts, terminals and password managers are never touched. Settings → **Desktop apps**.
- **SEBI, RBI, NSE, BSE, MCA and other regulator sites.** One click adds the site and its circulars pages. The
  assistant reads tables into Excel or CSV and downloads circular PDFs, following each site's robots.txt and pacing
  its requests. Web access can also run with the offline model. Google search uses the official Programmable
  Search API (or Brave), not scraping.
- **Online code help.** When the local model's Python result is not what you wanted, click **Not what I wanted —
  ask the online model**. Star Desk sends your request and the column names and types (never the file contents)
  to your online API model and runs the new code here, in the sandbox. We chose the official API over automating
  the ChatGPT website: website automation breaks the site's terms, breaks when the page changes, needs a stored
  login, and would bypass the privacy guard.

| Desktop app control | Online code help | Teams chat settings |
|---|---|---|
| ![](docs/screenshots/180-desktop-approval.png) | ![](docs/screenshots/182-code-not-what-i-wanted.png) | ![](docs/screenshots/183-settings-teams-chat.png) |
| ![](docs/screenshots/181-desktop-done-dark.png) | ![](docs/screenshots/185-settings-online-code-help-dark.png) | ![](docs/screenshots/184-settings-web-scraping.png) |

### Team reporting: job results to a Teams channel (v2.5)

IT can see in one Teams channel how the jobs run on every PC. The jobs are scheduled skills, hot folders, email
triggers, flows and ▶ Run of a skill. **Chats are never reported.**

- Each card says which PC, which task, ✅ success or ❌ failure with the reason, a one-line brief (with the names of
  the output files), and when it ran and for how long. No file contents, email text or AI answers are sent.
- It is off by default. Paste a Teams **Workflows** webhook (or a legacy Incoming Webhook) in Settings → **Team
  reporting**, or deploy it to every PC with Group Policy (`TeamReporting`, `TeamsWebhookUrl`, `TeamReportLabel`).
- It works offline-first: reports wait in a local queue until the network is back, and are batched and
  rate-limited. A job never waits for Teams.

| Team reporting | Dark | Set by Group Policy |
|---|---|---|
| ![](docs/screenshots/160-team-report.png) | ![](docs/screenshots/161-team-report-dark.png) | ![](docs/screenshots/162-team-report-locked.png) |

### For IT: MSI, Group Policy, signed offline updates and a quality score (v2.4)

- **Per-machine MSI** for Intune, Configuration Manager or Group Policy software installation: `msiexec /i StarDesk-2.10.1.msi /qn`.
- **Group Policy templates** (`deploy/policy/StarDesk.admx` + `.adml`). IT can:
  - lock online mode off, or allow only some providers;
  - push approved folders, and allow only those;
  - require approval for every edit and fix the privacy guard;
  - turn the code runner, connected features, remote plug-ins and parallel helpers off;
  - set the Microsoft 365 and Google app IDs.

  Locked settings show **🔒 Set by your organisation**.
- **Signed offline updates.** IT builds a `.sdupdate` package with `scripts/make_update_package.py` and shares it on a
  folder. Star Desk checks the Ed25519 signature and the checksums, then offers **Install** in Settings → Updates. It
  never downloads anything.
- **Quality test set.** 53 everyday tasks run with the active model and are scored automatically: Excel, Word, PDF,
  PowerPoint, files, analysis, review and writing. Run it from Settings → Diagnostics or with
  `cowork-backend.exe --quality`. Settings → Local models also recommends a model for the PC's memory.

See [docs/deployment.md](docs/deployment.md).

| Managed by your organisation | Updates | Quality test set (dark) | Model recommendation |
|---|---|---|---|
| ![](docs/screenshots/150-policy.png) | ![](docs/screenshots/151-updates.png) | ![](docs/screenshots/152-quality-dark.png) | ![](docs/screenshots/153-recommendation.png) |

### Opt-in connected features: web, Microsoft 365, Google Drive, remote plug-ins, parallel helpers (v2.3)

Star Desk stays offline by default. In **online mode** you can switch on, one by one, in Settings → **Connected (online)**:

- **Web access**, only for the sites you list (intranet names work too), with an optional search page. Pages are read as data, never as instructions.
- **Microsoft 365**: SharePoint and OneDrive files, Outlook 365 mail and Teams channels. Posting to Teams always asks first.
- **Google Drive**: find files and save copies. Google Docs, Sheets and Slides arrive as Office files, and Undo removes the copy.
- **Remote plug-in (MCP) servers** over HTTPS, with a saved token or a sign-in.

You sign in with a one-time code in your browser. Tokens are stored encrypted (DPAPI), and IT sets the app's client IDs. Whatever these features send passes the privacy guard: PAN, Aadhaar, card and bank numbers never leave the PC through them.

**Parallel helpers** split independent work across helpers that run at the same time, for example *"summarise each branch's invoices"*. Helpers can only read files. Offline, they run when there is enough memory for extra AI-engine slots.

| Connected settings | Web answer | Parallel helpers (dark) | Remote plug-in |
|---|---|---|---|
| ![](docs/screenshots/140-connected.png) | ![](docs/screenshots/141-web-answer.png) | ![](docs/screenshots/142-helpers-dark.png) | ![](docs/screenshots/143-remote-mcp.png) |

### Projects, voice dictation and a guided first task (v2.2)

**Projects.** Group chats under a project with its own instructions (*"use INR with the Indian number format"*), reference files and a large memory. Star Desk may *suggest* something to remember — *"The weekly close report goes to Anita every Monday"* — but nothing is saved until you click **Save** (or edit it first, or dismiss it).

**Talk instead of typing.** Hold 🎙 in the chat box or the Quick-Prompt bar and speak; the local Whisper model turns it into text on this PC (download it once in Settings → Models). Nothing is sent until you press Send.

**A result in the first two minutes.** Setup can add a *Star Desk sample* folder with a messy spreadsheet, meeting notes and a contract, and the first chat suggests three one-minute tasks to try on them.

| First task | Project | Memory suggestion (dark) | Dictation |
|---|---|---|---|
| ![](docs/screenshots/130-first-task.png) | ![](docs/screenshots/131-project.png) | ![](docs/screenshots/132-memory-suggestion-dark.png) | ![](docs/screenshots/133-dictation.png) |

### Python analysis, Word review and live Excel summaries (v2.1)

**Python for the hard questions.** When a request needs real analysis — a trend with a moving average, a correlation, a forecast, an unusual chart — Star Desk writes a short Python script and runs it in a **locked-down sandbox**: no internet, it can read only your approved folders and write only into a new *Python output* folder, with time and memory limits (on Windows: a Job Object and Low integrity). You see the code in the step, the chart and printed results in the preview, the files in Deliverables, and Undo removes them. Turn it off or change the limits in Settings → **Code runner**.

**Review a contract like a lawyer.** *"Review the supplier contract: 24-month term, 60 days notice, cap the liability"* produces *Supplier agreement (reviewed).docx* with real **tracked changes** and **margin comments** — accept or reject each one in Word. The original is never touched.

**Excel that stays live.** Pivot-style summaries are built from `SUMIFS`/`COUNTIFS` formulas on a new sheet, so they update when the data changes; native Excel charts can be added to any range, and PowerPoint decks can now include real, editable charts. Plug-in (MCP) servers also run isolated on Windows, with a memory cap, and are cleaned up completely when stopped.

| Python analysis | Word review | Live pivot (dark) | Code runner settings |
|---|---|---|---|
| ![](docs/screenshots/120-python.png) | ![](docs/screenshots/121-word-review.png) | ![](docs/screenshots/122-pivot-dark.png) | ![](docs/screenshots/123-code-settings.png) |

### Smarter multi-step work: plan → do → check (v2.0)

Ask for something with several parts — *"clean the sales sheet, then total it by region, then draft an email with the totals"* — and Star Desk first writes a short **checklist** you can watch, then does one step at a time. After each step it **checks the result itself**: did the tool succeed, does the new file exist and open? A failed step is retried once; if it still fails, Star Desk stops and tells you what failed and what is already done (or, if you turned it on, tries that step once on the online model — off by default, privacy guard applies).

Before a plan that **overwrites, moves, deletes, emails or edits an open Office file** runs, you see the whole plan at once: untick steps you don't want, rename or reorder them, then **Run plan** or **Cancel plan**. Approvals for risky single actions still appear as before. Schedules, hot folders and email triggers never wait for this preview.

Every chat now has a **Deliverables** tab on the right: all files the task created or changed, with Open, Show in folder, Compare (before/after), ↻ Refresh and Undo. Choose how this works in Settings → **Multi-step tasks**. Everything runs offline.

| Review the plan | Checked step by step | Deliverables (dark) | Compare |
|---|---|---|---|
| ![](docs/screenshots/110-plan-review.png) | ![](docs/screenshots/111-plan-checked.png) | ![](docs/screenshots/112-deliverables-dark.png) | ![](docs/screenshots/113-compare.png) |

### Email triggers: run a skill when an email arrives (v1.12)

Besides **Schedules** (by time) and **Hot folders** (by file), Star Desk can now react to email in Classic Outlook: *"when an email arrives from finance@… with an Excel attachment → clean it and update the summary"*. In the left pane, choose Schedules & Triggers → **+ Email trigger** and set:
- who it is from (an address, `@company.com`, or part of the name);
- the subject or body words to look for;
- the attachment types (`*.xlsx; *.csv`);
- where to save the attachments;
- the skill to run.

Outlook is checked about every 30 seconds, also while Star Desk sits in the tray, and each email runs only once. The run gets its own chat (`✉️ From finance@…: Q3 tracker.xlsx`) and a notification.

Mail that arrived while Star Desk was closed is not processed late unless you turn that on. A limit on runs per hour stops runaway loops.

The email is treated as information, never as instructions. Sending, deleting or moving mail still waits for your approval, and every action is in the audit log as *Email trigger*. Everything stays on this PC.

| New email trigger | Watching (dark) | The run | Form (dark) |
|---|---|---|---|
| ![](docs/screenshots/100-email-trigger-form.png) | ![](docs/screenshots/101-email-trigger-list-dark.png) | ![](docs/screenshots/102-email-trigger-run.png) | ![](docs/screenshots/103-email-trigger-form-dark.png) |

### Calmer, minimalist look (v1.11)

Star Desk has a quieter, cleaner look in light and dark: soft warm greys instead of blue, one gold accent that matches the star, more whitespace, rounder message bubbles and a floating message box, a modern Windows font, and labels without capital letters. Nothing else changed: every button, setting, shortcut and feature works exactly as before.

| Chat | Chat (dark) | New chat | Settings (dark) |
|---|---|---|---|
| ![](docs/screenshots/95-theme-chat.png) | ![](docs/screenshots/95-theme-chat-dark.png) | ![](docs/screenshots/96-theme-new-chat.png) | ![](docs/screenshots/97-theme-settings-dark.png) |

### New icon

Star Desk's icon is two glowing four-pointed stars. The **golden sun star** sits in front, and behind it a smaller **Earth star** glows blue, green and violet, like the Earth seen from space (v2.6). The icon appears on the taskbar, the desktop and Start-menu shortcuts, the installer, the system tray, notifications, the startup screen, the window header, the Quick-Prompt bar and the floating Office button. Small sizes (down to the 16-pixel tray icon) are drawn separately, with the stars further apart, so both stay readable on light and dark taskbars.

| Header (light / dark) | Floating button | Starting screen |
|---|---|---|
| ![](docs/screenshots/60-header-light.png) ![](docs/screenshots/60-header-dark.png) | ![](docs/screenshots/61-pill.png) | ![](docs/screenshots/62-starting.png) |

| Every icon size on white and on a dark taskbar | Quick-Prompt bar (dark) |
|---|---|
| ![](docs/screenshots/170-logo-sizes.png) | ![](docs/screenshots/171-quick-logo-dark.png) |

## Every page, light and dark

All screens of Star Desk v2.6 (splash, onboarding, chat, approvals, Deliverables, Undo, Memory, skills, schedules, hot folders, flows, projects, meeting recorder, every Settings section, audit log, Run Inspector, chat search, the floating button and the Quick-Prompt bar) are in [docs/screenshots/pages](docs/screenshots/pages).

| Light | Dark |
|---|---|
| ![](docs/screenshots/pages/00-all-pages-light.png) | ![](docs/screenshots/pages/00-all-pages-dark.png) |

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
                    office_live.py (v1.3 live COM bridge) · mcp_client.py (v1.2 MCP manager) · diff_docs.py (v1.8 compare/redline)
  devtools/         simulated Office object models (tests/demo) · mcp_echo_server.py (test MCP server)
  llm/              llama_manager.py · router.py · models.py (catalog/downloads) · mock.py
  security/         sandbox.py · backup.py (undo) · secrets.py (DPAPI)
  core/             settings, paths, db, errors · skills.py (playbooks) · memory.py (workspace notes)
                    scheduler.py · hot_folders.py (v1.8 watch folders) · packs.py (v1.8 .stardesk-pack)
  quality/          v2.4 quality test set: tasks.py (53 tasks + fixtures) · runner.py (scoring, reports, model advice)
  skills_builtin/   the 6 built-in skills (copied to %APPDATA%\StarDesk\skills on first start)
  tests/            pytest suite (499 tests) + fake llama-server
  backend.spec      PyInstaller --onedir spec
frontend/           Electron + React + TypeScript + Tailwind (Vite)
  electron/         main process (spawns the backend), preload bridge
  src/              UI: onboarding, 3 panes, approval modal, settings, skills, memory, light/dark theme (theme.ts + theme.css); QuickPrompt.tsx + Pill.tsx (quick.html, pill.html)
  electron-builder.yml, build/installer.nsh · build/icon.{svg,png,ico} + tray icons (rendered by scripts/make_icons.py)
scripts/            build_windows.ps1 (one-command build) · smoke_test.py (real-model e2e) · record_demo.mjs + demo_fixtures.py
                    make_update_package.py (v2.4 signed .sdupdate packages)
deploy/policy/      v2.4 Group Policy templates (StarDesk.admx + en-US/StarDesk.adml); see docs/deployment.md
demo/               stardesk-demo.mp4 (1080p) · stardesk-demo.gif
resources/bin/      llama-server.exe + DLLs (downloaded at build time)
.github/workflows/  CI: tests, Windows installer + MSI, silent installs, real-model smoke test
```

## Development

```bash
# Backend (Python 3.11)
cd backend
python3.11 -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest -q                                            # 499 tests (sandbox, undo, Excel, Word, PPT, zip, OCR, HITL, API, live Office, MCP, skills, memory, scheduler, batch, RAG, Brand Kit…)
python main.py --self-test                           # checks OCR, Excel, PDF, Word, PowerPoint, zip and imports
COWORK_DEV=1 python main.py --port 8765              # mock LLM if no llama-server is present

# Frontend
cd frontend
npm install
npm test && npm run build
npm run dev          # Electron + backend together
npm run dev:web      # UI in a browser against the backend on :8765 (token: dev-token)
npm run e2e:harness  # end-to-end harness (needs xvfb on Linux), see below
```

### End-to-end harness

`frontend/e2e/harness.cjs` starts the real Electron app and backend in a throw-away data folder, with a scripted
OpenAI-compatible model and a small local web site, and runs 23 scenarios:
- chat with tools;
- Tier 2 write + undo;
- Tier 3 approve and reject;
- Excel output and preview;
- sandboxed Python and the "Not what I wanted" button;
- 🌐 Web off (tools hidden and refused, the site never contacted) and on;
- Short, Normal and Deep dive answers (prompt and token limit);
- desktop control;
- the privacy guard masking a PAN;
- Stop;
- every Settings section;
- the audit log, schedules, diagnostics, chat search, the theme switch and the Quick-Prompt bar;
- no page errors.

Each scenario is checked in the window, through the API and on disk. It writes `frontend/e2e/out/report-<theme>.md`
and `.json` and a screenshot per scenario, and it runs in CI on every push (Tests (Linux), report uploaded as
`harness-report`).

```bash
cd frontend && npm run build
xvfb-run -a node e2e/harness.cjs light      # or dark; about 25 s
```

For real local inference in dev, put `llama-server(.exe)` and its DLLs in `resources/bin/` (or set `COWORK_LLAMA_BIN`) and a `.gguf` in `models/`.

### Build the Windows installer

On Windows with Python 3.11 and Node 20+:

```powershell
.\scripts\build_windows.ps1                 # → release\StarDesk-Setup-2.10.1.exe + release\win-unpacked\
.\scripts\build_windows.ps1 -Variant vulkan # GPU (Vulkan) build of llama.cpp
.\scripts\build_windows.ps1 -BundleModel D:\models\qwen2.5-3b-instruct-q4_k_m.gguf
```

The script runs the tests, downloads llama.cpp from GitHub and checks its SHA-256, builds the PyInstaller sidecar and runs its self-test, builds the UI, and packages the NSIS installer. CI does the same on every push.

### Demo recording

```bash
cd frontend
npm run record-demo     # → demo/stardesk-demo.mp4 (1920×1080) + demo/stardesk-demo.gif (960 px, 12 fps)
```

It needs `backend/.venv`, Playwright with Chromium, and FFmpeg on `PATH`. The script builds a `Finance_Demo` workspace (two scanned invoice PDFs + `tracker.xlsx`) and starts the real backend with `COWORK_DEV=1`. That backend uses the scripted fake model and a simulated Outlook (`COWORK_DEMO_OUTLOOK=1`, dev only), so the OCR, Excel writes, approval and Undo History in the video are real. It types the prompt at human speed, holds the Tier 3 approval for 3 s, approves, and opens Undo History.

`COWORK_DEMO_OFFICE=1` (dev only) similarly simulates open Excel / PowerPoint / Word / Outlook windows, so you can try Live Office on any OS.

## Data & privacy

- Settings, history index and chats: `%APPDATA%\StarDesk\` (moved automatically from `%APPDATA%\CoworkDesktop\` on the first start after the rename). Models: `%APPDATA%\StarDesk\models\`. Logs: `%APPDATA%\StarDesk\logs\`.
- Backups for Undo live in `%APPDATA%\StarDesk\history\<workspace id>\`, outside your folders (before v1.5 they were in a hidden `.cowork_history` folder inside each workspace; those older backups can still be undone). They are kept 30 days or up to 2 GB per workspace.
- The semantic search index lives in `cowork.db` and the embedding model in `%APPDATA%\StarDesk\embeddings\`; nothing is uploaded. Removing a folder (or its index) deletes its index entries.
- Meeting recordings (`me.wav`, `others.wav`, `transcript.md`) are kept in `%APPDATA%\StarDesk\recordings\` until you delete them in Settings → Meeting recorder (or the audio automatically after transcription, if you choose).
- Meeting transcripts are cached in `%APPDATA%\StarDesk\transcripts\` and speech models live in `%APPDATA%\StarDesk\models\whisper\`; audio never leaves the PC.
- In online mode the privacy guard keeps a per-chat placeholder map (`[PAN_1]` → value) in `cowork.db` so answers can show real values; it is deleted with the chat.
- Saved flows are plain JSON files in `%APPDATA%\StarDesk\flows\`; flow runs are listed in the audit log with the source *flow*.
- Pasted screenshots are saved in `%APPDATA%\StarDesk\clipboard_uploads\` and deleted after 7 days.
- The audit log and per-run metrics live in `cowork.db` (audit entries kept 90 days by default, adjustable 1–3650). Support bundles are written to your temp folder with secrets and personal details removed.
- API keys are encrypted with Windows DPAPI for your user account.
- In offline mode nothing leaves the PC. There is no telemetry.
