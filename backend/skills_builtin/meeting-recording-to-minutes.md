---
name: Meeting Recording → Minutes & Outlook Draft
description: Transcribe a meeting recording (a file, or a live recording from the Record Meeting button) offline, then write branded minutes with decisions and action items, and draft a follow-up email in Outlook.
triggers:
  - meeting recording
  - transcribe the meeting
  - recording to minutes
  - minutes from the recording
inputs:
  - name: recording
    prompt: Recording file (mp3, wav, m4a or ogg) or meeting recording folder
  - name: recipients
    prompt: Email the minutes to (addresses, separated by ;)
    default: nobody yet (leave the To line empty)
  - name: save_to
    prompt: Folder for the minutes
    default: the folder of the recording
steps:
  - Transcribe "{{recording}}" with audio_transcribe. If it says no speech model is installed, stop and tell the user to download one in Settings → Models. A live recording gives lines marked [Me] (this PC's microphone) and [Others] (everyone heard through the speakers).
  - From the transcript, pick out the meeting title, attendees mentioned, the decisions, and every action item with its owner and due date.
  - Create a Word document "<meeting title> - minutes.docx" in {{save_to}} with word_create (the Brand Kit template and logo are applied automatically) — a short summary, a Decisions section, an Action items table (Owner | Task | Due) and the key discussion points with their timestamps.
  - 'Create an Outlook draft to {{recipients}} with outlook_create_draft — subject "Minutes: <meeting title>", the action items as a short list in the body, and the minutes document attached. Do not send it.'
  - Reply with the action items and where the minutes and the draft are.
---

Write owners' names as they were spoken. "[Me]" is the person using this PC; use their name only if it is said in the meeting.
If an action item has no owner or date, write "TBD" — don't guess.
Transcripts can mishear names and numbers: mark anything uncertain with "(check)".
