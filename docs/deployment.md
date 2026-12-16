# Deploying Star Desk in an organisation (v2.4, v2.5)

This guide is for IT teams. It covers the per-machine MSI, Group Policy, signed offline updates, the quality test set
and team reporting to Teams.
The technical details are in SPEC.md §35.

## 1. Install with the MSI

Each release ships `StarDesk-<version>.msi` next to the per-user `StarDesk-Setup-<version>.exe`. The MSI installs
**per machine** into `C:\Program Files\StarDesk` and adds Start-menu and desktop shortcuts for every user.

```powershell
msiexec /i StarDesk-2.8.0.msi /qn /norestart /l*v C:\Windows\Temp\stardesk-install.log   # silent install
msiexec /x StarDesk-2.8.0.msi /qn /norestart                                            # silent uninstall
```

The MSI works with Intune (Line-of-business app), Configuration Manager and Group Policy software installation.
User data (`%APPDATA%\StarDesk`: settings, history, backups, models) is kept when the app is removed or upgraded.

Models are large, so they are not inside the MSI. Copy a `.gguf` file into `%APPDATA%\StarDesk\models` with your
usual file-deployment tool, or let users import one in Settings → Local models. Settings → Local models also
recommends a model for each PC's memory.

## 2. Group Policy

Copy the templates to your central store:

```
deploy\policy\StarDesk.admx        → \\<domain>\SYSVOL\<domain>\Policies\PolicyDefinitions\
deploy\policy\en-US\StarDesk.adml  → \\<domain>\SYSVOL\<domain>\Policies\PolicyDefinitions\en-US\
```

The settings appear under **Computer Configuration** and **User Configuration → Administrative Templates →
Star Desk**. They are stored in `Software\Policies\StarDesk`. When the same value is set in both places, the
computer value wins. Star Desk reads the policy when it starts.

| Policy (value name) | Type | Effect |
|---|---|---|
| Allow online mode (`AllowOnlineMode`) | 0/1 | 0: online mode is off, and API keys cannot be saved. |
| AI mode (`LlmMode`) | `local` / `cloud` | Fixes the AI mode. |
| Allowed online providers (`AllowedProviders`) | text | For example `anthropic,openai`. Other providers cannot be chosen. |
| Approved folders (`ApprovedFolders`) | list | Added to every user's approved folders. Users cannot remove them. |
| Only approved folders (`RestrictFoldersToApproved`) | 0/1 | 1: users may add only folders inside the approved ones. |
| Ask before edits (`RequireApprovalForEdits`) | 0/1 | 1: every Tier 2 file change asks first. |
| Privacy guard (`PrivacyGuardMode`) | `warn` / `auto_mask` | Fixes the privacy guard. It cannot be turned off. |
| Code runner (`AllowCodeRunner`) | 0/1 | 0: Python analysis is off. |
| Connected features (`AllowConnectedFeatures`) | 0/1 | 0: web access, Microsoft 365, Google Drive and remote MCP servers are all off. |
| Remote MCP servers (`AllowRemoteMcp`) | 0/1 | 0: only local plug-ins run. |
| Parallel helpers (`AllowParallelHelpers`) | 0/1 | 0: helpers are off. |
| Web sites (`WebAllowedDomains`) | list | Fixes the web allow-list. |
| Microsoft 365 app (`M365ClientId`, `M365Tenant`) | text | The Entra ID app (public client, device-code flow) used for sign-in. |
| Google app (`GoogleClientId`, `GoogleClientSecret`) | text | The Google OAuth "TVs and limited input" client. |
| Update folder (`UpdateFolder`) | text | A share that Star Desk checks for `.sdupdate` packages. |
| Update keys (`UpdatePublicKeys`) | list | Public keys whose signatures are trusted. |
| Unsigned updates (`AllowUnsignedUpdates`) | 0/1 | 1: unsigned packages are accepted. Use this only in a test lab. |
| Team reporting (`TeamReporting`) | 0/1 | 1: job results go to the Teams channel (on and locked). 0: off and locked. See section 5. |
| Teams webhook (`TeamsWebhookUrl`) | text | The channel's webhook URL. Users cannot see or change it in the app. |
| PC label (`TeamReportLabel`) | text | Shown with this PC's reports, for example `Accounts – Desk 3`. |
| Hide file names (`TeamReportHideFileNames`) | 0/1 | 1: reports list output files by type only. |
| Web in offline mode (`AllowWebInLocalMode`) | 0/1 | 0: web access works only in online mode (v2.7). |
| Online code help (`AllowOnlineCodeHelp`) | 0/1 | 0: Python code is never asked from an online model. Also off when `AllowOnlineMode` is 0. |
| Desktop app control (`AllowDesktopControl`) | 0/1 | 0: the assistant cannot read or drive other apps' windows. |
| Chat from Teams (`AllowTeamsChat`) | 0/1 | 0: Teams chat is off. Also off when `AllowConnectedFeatures` is 0. See section 6. |
| Approve from Teams (`TeamsChatRemoteApproval`) | 0/1 | 0: actions asked for from Teams must be approved on the PC. |
| Visual mode (`AllowVisualMode`, 2.10.1) | 0/1 | 0: the Visual toggle and Visual flows are off and locked; no visible browser, no mouse control. |

A policy can only **restrict or pre-set** a setting. It never switches an online feature on (the one exception is
`TeamReporting`, which sends to your own channel), so `1` on an
"Allow …" policy only means "the user may choose". Locked settings show **🔒 Set by your organisation**. Settings
also shows a **Managed by your organisation** banner, and `GET /api/policy` lists what is locked. Unknown or invalid
values are ignored, and they are listed in the banner and the log.

To test without a domain, put the same values in a JSON file and point `COWORK_POLICY_FILE` at it:

```json
{"AllowOnlineMode": 0, "ApprovedFolders": ["D:\\Finance"], "RestrictFoldersToApproved": 1}
```

`cowork-backend.exe --self-test` prints the policy it found (`policy: <source> locked=…`).

## 3. Signed offline updates

Star Desk never downloads updates itself. IT builds a signed **`.sdupdate`** package and shares it.

```powershell
# once: make a key pair. Keep the .pem secret; publish the .pub text by policy (UpdatePublicKeys)
python scripts\make_update_package.py --keygen keys\stardesk-update
# for each release
python scripts\make_update_package.py --installer release\StarDesk-2.4.1.msi --version 2.4.1 `
    --key keys\stardesk-update.pem --notes "Fixes …" --out \\fileserver\stardesk\StarDesk-2.4.1.sdupdate
```

A package is a zip that holds `manifest.json` (product, version, minimum version, notes, SHA-256 and size of the
installer), `manifest.sig` (an Ed25519 signature of the manifest) and the installer. Star Desk refuses a package
when:

- the signature is not from a trusted key;
- a checksum or size does not match;
- the zip holds extra files or path tricks;
- the version is not newer than the installed one;
- the installed version is older than the minimum version.

Users see the newest valid package in Settings → **Updates**. They can also import one with **Import update
package…**. Every import and install is written to the audit log. Before **Install** runs the MSI (`msiexec /i …
/qn /norestart`) or the setup (`/S`), the package is checked again. Keys can also be bundled in
`resources\update_keys\*.pub`.

## 4. The quality test set

The quality test set is 53 everyday office tasks in 8 groups: Excel, Word, PDF, PowerPoint, files, analysis,
review and writing. Each task runs in a throw-away folder with the active model, and its results are checked
automatically: the files were created, the values are right and the answer names the facts. Use it to choose a model
for your hardware or to check a new release before you roll it out.

- In the app: Settings → Diagnostics & Repair → **Quality test set**. You can run some groups or all of them, then
  **Open full report** (HTML).
- From the command line, on a test PC:

```powershell
"C:\Program Files\StarDesk\resources\backend\cowork-backend.exe" --quality --categories excel,pdf --out C:\temp\quality
```

The command writes `quality.json` and `quality.html` and prints the score. The tests check every task's reference
solution, so a perfect model scores 100 %.

## 5. Team reporting to a Teams channel (v2.5)

Every PC can post the result of each **job** to one Teams channel:

- scheduled skills;
- hot folders;
- Outlook email triggers;
- saved Flows;
- ▶ Run of a skill.

Chats and Quick-Prompt requests are never reported.

Each report says:

- the PC (label, computer name and Windows user);
- the task and what started it;
- ✅ Success, ❌ Failed (with the error code and a one-line reason), ⏸️ Waiting for approval (only after 30 minutes by default) or ⏹️ Stopped;
- a one-line brief with the names of the output files;
- the start time and how long it took.

No file contents, email text or AI answers are sent. Full paths are shortened to file names. User names, e-mail
addresses and ID numbers are masked.

**Setup**

1. In Teams, open the channel, then **⋯ → Workflows → "Post to a channel when a webhook request is received"**, and
   copy the URL. A legacy *Incoming Webhook* URL also works.
2. Either set the policies `TeamReporting = 1` and `TeamsWebhookUrl = <url>` (and optionally `TeamReportLabel`)
   for the PCs, or paste the URL on each PC in Settings → **Team reporting** and switch it on. A URL saved in the app
   is stored encrypted (DPAPI). A URL set by policy is in the registry, where users of the PC can read it.
3. Click **Send test message**.

Reports wait in a local queue. When a PC is offline, or Teams is busy, they are sent later, for up to 7 days. Several
results are combined into one card, and at most one message is posted every 2 seconds. A job never waits for Teams. Every post is
written to the audit log (source `team_report`). While reporting is on, users see *"Job results are reported to your
organisation's Teams channel"* in Settings and in Diagnostics.

## 6. Chat with Star Desk from Teams (v2.7)

A user can send requests to their own Star Desk from a Teams chat, also from the Teams phone app, and get the
answer in the same chat. It uses the Microsoft 365 sign-in of section 2 (no bot, no public endpoint, no Azure
service): Star Desk polls the one chat the user chose with Microsoft Graph and posts its replies there.

**Setup (IT, once)**

1. In the Entra ID app registration used for `M365ClientId`, add the delegated Microsoft Graph permission
   **`Chat.ReadWrite`** and grant admin consent (or let users consent).
2. Leave `AllowTeamsChat` unset (or `1`). Set `TeamsChatRemoteApproval = 0` if actions must be approved on the PC.

**Setup (user)**

1. Settings → **Teams chat** → switch it on, sign in to Microsoft 365 (sign in again if an older sign-in did not
   include chats).
2. **Choose…** the chat to use, for example a chat with yourself, then **Send a test message**.
3. In that chat send `help`, `status`, `new`, `stop`, `approve`, `reject`, or any request. Start a request with
   `web:` to let it use web sites (off otherwise), `deep:` for a detailed answer or `short:` for a concise one (v2.8).

Only messages written by the signed-in user in the chosen chat are read. Messages posted by Star Desk start with ⭐
and are skipped. Every request and command is written to the audit log (source `teams_chat`). Approvals asked from
Teams follow the same tiers as on the PC. PAN, Aadhaar, card and account numbers are masked in replies by default.
The PC must be on, with Star Desk running.

## 7. Desktop app control and regulator web sources (v2.7)

- **Desktop apps** (off by default): the assistant reads a window through Windows UI Automation (buttons, fields,
  lists) and clicks or types into it. Each action asks first (Tier 3); apps listed as trusted ask at Tier 2. Password
  fields, UAC and sign-in prompts, terminals, the registry editor, Task Manager and password managers are always
  blocked. Add more programs to *Blocked apps*. Policy: `AllowDesktopControl`.
- **Regulator sites**: Settings → Connected → Web access offers presets for SEBI, RBI, NSE, BSE, MCA, IRDAI, PFRDA,
  e-Gazette and PIB. Star Desk follows each site's `robots.txt`, waits between requests, and saves tables to Excel
  or CSV and circulars (PDF) to *Downloads from the web*. Web access can also run in offline AI mode
  (`AllowWebInLocalMode`): pages are read, and the text stays with the local model.
- **Google search** goes through the official Programmable Search JSON API (or the Brave Search API) with a key the
  user saves in Settings; google.com pages are not scraped.
- **Online code help**: when the local model's Python does not do what the user wanted, Star Desk can ask the
  online API model for better code. Only the request and column names and types are sent (sample values only if the
  user allows, masked). The code runs locally in the sandbox. Policy: `AllowOnlineCodeHelp`.
