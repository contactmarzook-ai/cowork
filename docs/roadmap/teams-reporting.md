# Teams job reporting for deployed PCs (after v2.4, before the final report)

Owner's request, word for word:

> Each user system installed with this app will send me every successful or the failed task. Just summary, not summary, just what is the task, whether it is success or failure, and just a brief about the task, and the failure reason it failed, and just success. Okay, through Teams. Okay, I will give the Teams webhook, and each system will be given. Suppose I am deploying this into 10 system at their successful running of their job, it will give me the out. Not for the specific chats, like they can run a chats, that's okay. Just some task or something that fails or something they run that is success, that we need, okay, right? Not the every task that they were running or every chat they are doing, just refacing, not that. Just you plan it and schedule accordingly. You are the senior most person in the developing architecture and everything, system applications, okay, product delivery owner. Take the full ownership and you just work on it, and you accordingly you do it. Okay, this schedule after all the job. Okay.

## Plan (product owner decisions)

**What is reported: jobs only, never chats.** One Teams message per finished job run from:
scheduled skills, hot folders, Outlook email triggers, saved Flows and skill runs (▶ Run). Normal chats and
Quick-Prompt requests are **never** reported. Each source can be switched off.

**Message content (short, fixed fields, written by code, no AI summary):**
- PC name (+ an optional label the admin sets, e.g. "Accounts – Desk 3") and Windows user name
- Task: the skill / flow / trigger name and what started it (schedule, hot folder file name, email trigger rule)
- Result: ✅ Success · ❌ Failed · ⏸️ Waiting for approval (only if it waits longer than a set time) · ⏹️ Stopped
- Brief: one line, e.g. "Invoice PDFs → Excel Tracker on 12 files; wrote Tracker.xlsx" (outputs listed by file name)
- Failure reason: the error code and a one-line reason (e.g. `NOT_FOUND – Invoices folder not found`)
- Started at, duration
No file contents, chat text, email bodies or model output are sent. Names and reasons pass through the v1.9
redaction (API keys, e-mail addresses, ID numbers masked); an option hides file names too.

**Teams delivery:**
- The admin pastes one webhook URL (Teams **Workflows** "Post to a channel when a webhook request is received"
  URL — the current Microsoft way — or a legacy Incoming Webhook URL). The payload is an Adaptive Card (Workflows)
  or a MessageCard (legacy), chosen from the URL. HTTPS only; uses the system proxy.
- Rollout to 10+ PCs: set it once in Settings → **Team reporting**, or deploy it with the v2.4 Group Policy /
  config file so every PC gets the same URL and the user cannot change it. The URL is stored encrypted (DPAPI).
- **Send test message** button; the last delivery status shows in Settings and in Diagnostics.

**Reliability and offline behaviour:**
- Reports go into a local outbox (SQLite). A sender retries with backoff when the PC is offline or Teams is down;
  queued reports are sent when the network returns (kept up to 7 days). Reporting never slows down or fails a job.
- Rate limit (e.g. at most 1 message every 2 s, bursts batched into one card listing several runs) so Teams'
  webhook limits are respected.
- This is the only feature that sends data out in offline mode, so it is **off by default** and shows a clear
  notice "Job results are reported to your organisation's Teams channel" in Settings and in the About box.
  Every send is recorded in the audit log (source `team_report`).

**Verify:** backend tests with a fake webhook server (payload shape for both URL kinds, chats not reported,
each source reported, redaction, outbox retry while offline then delivery, batching/rate limit, policy-locked
URL); UI tests; Electron/xvfb check of the Settings section in light and dark; self-test check for the outbox.
