---
name: Meeting Recording → Minutes & Outlook Draft
description: Transcribe a meeting recording offline, then write branded minutes with decisions and action items, and draft a follow-up email in Outlook.
triggers:
  - meeting recording
  - transcribe the meeting
  - recording to minutes
  - minutes from the recording
inputs:
  - name: recording
    prompt: Recording file (mp3, wav, m4a or ogg)
  - name: recipients
    prompt: Email the minutes to (addresses, separated by ;)
steps:
  - Transcribe "{{recording}}" with audio_transcribe. If it says no speech model is installed, stop and tell the user to download one in Settings → Models.
  - From the transcript, pick out the meeting title, attendees mentioned, the decisions, and every action item with its owner and due date.
  - Create a Word document "<recording name> - minutes.docx" next to the recording with word_create (the Brand Kit template and logo are applied automatically) — a short summary, a Decisions section, an Action items table (Owner | Task | Due) and the key discussion points with their timestamps.
  - 'Create an Outlook draft to {{recipients}} with outlook_create_draft — subject "Minutes: <meeting title>", the action items as a short list in the body, and the minutes document attached. Do not send it.'
  - Reply with the action items and where the minutes and the draft are.
---

Write owners' names as they were spoken. If an action item has no owner or date, write "TBD" — don't guess.
Transcripts can mishear names and numbers: mark anything uncertain with "(check)".
