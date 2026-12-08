---
name: Invoice PDFs → Excel Tracker
description: Read every invoice PDF (scanned or digital) in a folder and add vendor, invoice number, date and total to an Excel tracker.
triggers:
  - invoice pdfs
  - invoice totals
  - invoices into excel
  - update the tracker
inputs:
  - name: folder
    prompt: Folder with the invoice PDFs
    default: Invoices
  - name: tracker
    prompt: Excel tracker file
    default: tracker.xlsx
steps:
  - List the PDF and image files in the folder "{{folder}}" (search_files or list_dir).
  - For each invoice, extract the text with pdf_extract_text (OCR runs automatically for scans) and note the vendor, invoice number, invoice date and total amount.
  - Inspect the Excel tracker "{{tracker}}" (excel_inspect) to see its sheet and column names. If it doesn't exist, create it with columns Vendor, Invoice No, Date, Amount, Status.
  - Write the existing rows plus one new row per invoice (Status = New) back to the tracker sheet. Skip invoices whose number is already in the tracker.
  - Reply with a short table of the invoices added, the grand total and any invoice you could not read.
---

Amounts: copy them exactly as printed (no rounding) and store them as numbers, not text. Dates: use YYYY-MM-DD.
If a field is unreadable, leave it empty and say which file it came from. Never invent numbers.
