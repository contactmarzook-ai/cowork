---
name: Folder Cleanup & Monthly Organizer
description: Tidy a cluttered folder (like Downloads) into monthly sub-folders (YYYY-MM), and list possible duplicates for review.
triggers:
  - clean up my downloads
  - organize this folder
  - tidy the folder
  - sort files by month
inputs:
  - name: folder
    prompt: Folder to organize
    default: Downloads
  - name: by
    prompt: Group by (month or extension)
    default: month
steps:
  - List everything in "{{folder}}" (list_dir) and summarize what is there by file type and month.
  - Show the plan first — organize_files with rule "by_{{by}}" (by_month → "YYYY-MM" folders by last-modified date; by_extension → Documents, Spreadsheets, PDFs, Images…) and dry_run true.
  - Apply the same plan — organize_files with the same rule and dry_run false (files are moved, never deleted; one Undo puts them back).
  - Find files that look like duplicates (same name with "(1)", "copy" or the same size) and list them — do NOT delete them.
  - Reply with how many files moved where, and the list of possible duplicates for the user to decide.
---

Never delete anything in this playbook. Leave hidden and system files where they are.
