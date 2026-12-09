# Deploying Star Desk in an organisation (v2.4)

This guide is for IT teams. It covers the per-machine MSI, Group Policy, signed offline updates and the quality test set.
The technical details are in SPEC.md §35.

## 1. Install with the MSI

Each release ships `StarDesk-<version>.msi` next to the per-user `StarDesk-Setup-<version>.exe`. The MSI installs
**per machine** into `C:\Program Files\Star Desk` and adds Start-menu and desktop shortcuts for every user.

```powershell
msiexec /i StarDesk-2.4.0.msi /qn /norestart /l*v C:\Windows\Temp\stardesk-install.log   # silent install
msiexec /x StarDesk-2.4.0.msi /qn /norestart                                            # silent uninstall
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

A policy can only **restrict or pre-set** a setting. It never switches an online feature on, so `1` on an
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
"C:\Program Files\Star Desk\resources\backend\cowork-backend.exe" --quality --categories excel,pdf --out C:\temp\quality
```

The command writes `quality.json` and `quality.html` and prints the score. The tests check every task's reference
solution, so a perfect model scores 100 %.
