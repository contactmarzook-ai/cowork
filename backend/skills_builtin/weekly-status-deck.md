---
name: Weekly Status Deck (.pptx) from Folder
description: Build a short PowerPoint status deck from the files in a project folder (Excel numbers, Word/PDF updates).
triggers:
  - status deck
  - weekly status
  - status presentation
  - weekly update slides
inputs:
  - name: folder
    prompt: Project folder
  - name: week
    prompt: Week (e.g. 8–12 Dec)
steps:
  - List the files in "{{folder}}" changed in the last 7 days (list_dir / search_files).
  - Read the key ones — excel_inspect for spreadsheets, word_read for .docx, pdf_extract_text for PDFs — and note the progress, the numbers that changed, risks and next steps.
  - Build "Status - {{week}}.pptx" in the folder with ppt_create — a title slide, Highlights, Key numbers (a table), Risks & issues, Next steps, and a summary slide. At most 6 bullets per slide.
  - Reply with the slide titles and the deck path.
---

Use only facts from the files. Put the source file name in each slide's speaker notes.
