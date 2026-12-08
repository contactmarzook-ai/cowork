---
name: Meeting Notes → Action Items + Outlook Draft
description: Turn meeting notes (Word, PDF or text) into tidy minutes with an action-item table, and draft an Outlook email to the attendees.
triggers:
  - meeting notes
  - action items
  - minutes of the meeting
  - send the minutes
inputs:
  - name: notes
    prompt: Notes file (docx, pdf or txt)
  - name: recipients
    prompt: Email the minutes to (addresses, separated by ;)
steps:
  - Read the notes file "{{notes}}" (word_read for .docx, pdf_extract_text for .pdf, read_text_file otherwise).
  - Pick out the decisions, and every action item with its owner and due date.
  - Create a Word document "<notes name> - minutes.docx" next to the notes with word_create — a short summary, a Decisions section and an Action items table (Owner | Task | Due).
  - 'Create an Outlook draft to {{recipients}} with outlook_create_draft — subject "Minutes: <meeting title>", the action items as a short list in the body, and the minutes document attached. Do not send it.' 
  - Reply with the action items and where the minutes and the draft are.
---

Keep owners' names exactly as written in the notes. If an action item has no owner or date, write "TBD" — don't guess.
