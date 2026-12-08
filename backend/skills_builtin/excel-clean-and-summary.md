---
name: Excel Data Cleaning & Summary Report
description: Clean an Excel/CSV export (spaces, duplicates, types), save a cleaned copy, total it by a column and produce a one-page PDF summary.
triggers:
  - clean this excel
  - clean the spreadsheet
  - remove duplicates
  - summary report
inputs:
  - name: file
    prompt: Excel or CSV file
  - name: group_by
    prompt: Summarize totals by which column?
    default: Region
steps:
  - Inspect "{{file}}" with excel_inspect (sheets, columns, types, empty cells).
  - Clean it with excel_transform into a NEW file "<name>_cleaned.xlsx" — trim spaces, remove duplicate rows, fix number and date columns, drop fully empty rows.
  - Total the numeric columns grouped by "{{group_by}}" with excel_transform and write it as a "Summary" sheet in the cleaned file.
  - Create a one-page PDF "<name>_summary.pdf" with pdf_create_report — what was cleaned (rows before/after, duplicates removed) and the summary table.
  - Reply with the key totals and the two output files.
---

Never overwrite the original file. If the group-by column doesn't exist, use the closest match and say so.
