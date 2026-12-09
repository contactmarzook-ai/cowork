"""Quality test set (SPEC §35.4): realistic office tasks with input files, checks and reference solutions.

Paths in prompts, reference arguments and checks use ``{dir}`` for the task's own folder. Every check is about the
result (files and their contents, the answer, what stayed unchanged), so any model or release can be scored.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

CATEGORIES = {
    "excel": "Excel", "word": "Word", "pdf": "PDF", "ppt": "PowerPoint", "files": "Files and folders",
    "analysis": "Analysis", "review": "Review and compare", "writing": "Writing",
}


@dataclass
class Task:
    id: str
    category: str
    title: str
    prompt: str
    fixtures: list[str]
    checks: list[dict]
    reference: list[list[tuple[str, dict]]] = field(default_factory=list)  # tool-call turns
    answer: str = "Done."


# ---------------------------------------------------------------------------
# input files
# ---------------------------------------------------------------------------
REGIONS = ["North", "South", "East", "West"]
REPS = {"North": "Asha", "South": "Ravi", "East": "Meera", "West": "Karthik"}
MONTHS = ["Jul", "Aug", "Sep", "Oct", "Nov"]


def sales_rows() -> list[list[Any]]:
    rows = []
    for mi, m in enumerate(MONTHS):
        for ri, r in enumerate(REGIONS):
            rows.append([r, REPS[r], m, 20000 + 1000 * ri + 1500 * mi])
    return rows  # 20 rows; North total = 20000*5 + 1500*(0+1+2+3+4) = 115000


SALES_TOTAL = {r: sum(x[3] for x in sales_rows() if x[0] == r) for r in REGIONS}
INVOICES = [
    ["INV-101", "Acme Supplies", "2026-09-02", 48000, 8640, "Paid"],
    ["INV-102", "Brightline Logistics", "2026-09-05", 125000, 22500, "Unpaid"],
    ["INV-103", "Acme Supplies", "2026-09-11", 15500, 2790, "Unpaid"],
    ["INV-104", "Coral Print House", "2026-09-14", 9200, 1656, "Paid"],
    ["INV-105", "Delta Facility Services", "2026-09-20", 67000, 12060, "Unpaid"],
    ["INV-106", "Brightline Logistics", "2026-09-22", 54000, 9720, "Paid"],
    ["INV-107", "Evergreen IT", "2026-09-25", 210000, 37800, "Paid"],
    ["INV-108", "Coral Print House", "2026-09-28", 4300, 774, "Unpaid"],
]
INV_COLS = ["Invoice", "Vendor", "Date", "Amount", "Tax", "Status"]
NOTES = (
    "Weekly ops meeting — 3 Nov 2026\nAttendees: Asha, Ravi, Meera, Karthik\n\n"
    "- Warehouse move is confirmed for 15 December.\n- Ravi will get three transport quotes by Friday.\n"
    "- Meera to update the price list and send it to all reps.\n- Budget for the move: ₹4,50,000.\n"
    "- Next meeting on 10 November.\n")
MEMO = ["Internal memo: travel policy update",
        "From 1 January 2027, domestic flights must be booked at least 14 days ahead.",
        "Hotel stays are capped at ₹6,000 per night in metro cities and ₹4,000 elsewhere.",
        "Taxi receipts above ₹1,500 need a manager's approval.",
        "Questions go to the finance helpdesk."]
CONTRACT = ["Supplier agreement", "1. Term. This agreement runs for 12 months from the start date.",
            "2. Payment. Invoices are payable within 30 days of receipt.",
            "3. Termination. Either party may terminate with 30 days notice.",
            "4. Liability. Liability is unlimited for both parties.",
            "5. Governing law. The laws of India apply."]
CONTRACT_V2 = ["Supplier agreement", "1. Term. This agreement runs for 24 months from the start date.",
               "2. Payment. Invoices are payable within 30 days of receipt.",
               "3. Termination. Either party may terminate with 60 days notice.",
               "4. Liability. Liability is capped at the fees paid in the last 12 months.",
               "5. Governing law. The laws of India apply."]


def _xlsx(path: Path, cols: list[str], rows: list[list[Any]], sheet: str = "Data") -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(cols)
    for r in rows:
        ws.append(r)
    wb.save(path)


def _docx(path: Path, paras: list[str]) -> None:
    import docx

    d = docx.Document()
    d.add_heading(paras[0], 1)
    for p in paras[1:]:
        d.add_paragraph(p)
    d.save(path)


def _pdf(path: Path, pages: list[list[str]]) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4)
    for lines in pages:
        y = 800
        for ln in lines:
            c.drawString(60, y, ln)
            y -= 18
        c.showPage()
    c.save()


def _pptx(path: Path, slides: list[tuple[str, list[str]]]) -> None:
    from pptx import Presentation

    prs = Presentation()
    for title, bullets in slides:
        s = prs.slides.add_slide(prs.slide_layouts[1])
        s.shapes.title.text = title
        tf = s.placeholders[1].text_frame
        tf.text = bullets[0]
        for b in bullets[1:]:
            tf.add_paragraph().text = b
    prs.save(path)


def _sales(d: Path) -> None:
    rows = sales_rows()
    rows.insert(5, list(rows[4]))  # a duplicate
    rows.insert(9, [None, None, None, None])  # a blank row
    rows[12][3] = str(rows[12][3])  # a number stored as text
    _xlsx(d / "Sales.xlsx", ["Region", "Rep", "Month", "Amount"], rows)


def _monthly(d: Path) -> None:
    _xlsx(d / "Monthly.xlsx", ["Month", "Revenue", "Cost"],
          [["Apr", 410000, 300000], ["May", 455000, 318000], ["Jun", 432000, 325000],
           ["Jul", 498000, 341000], ["Aug", 512000, 352000], ["Sep", 547000, 360000]])


def _invoices(d: Path) -> None:
    _xlsx(d / "Invoices.xlsx", INV_COLS, INVOICES)


def _vendors(d: Path) -> None:
    _xlsx(d / "Vendors.xlsx", ["Vendor", "Category"],
          [["Acme Supplies", "Stationery"], ["Brightline Logistics", "Transport"], ["Coral Print House", "Printing"],
           ["Delta Facility Services", "Facilities"], ["Evergreen IT", "IT"]])


def _contacts(d: Path) -> None:
    (d / "contacts.csv").write_text("Name,Email,City\n  Asha Rao ,asha@acme.example, Pune\nRavi K,ravi@acme.example,"
                                    "Chennai \nMeera S,meera@acme.example,Mumbai\n", encoding="utf-8")


def _notes(d: Path) -> None:
    (d / "Meeting notes.txt").write_text(NOTES, encoding="utf-8")


def _memo(d: Path) -> None:
    _docx(d / "Travel memo.docx", MEMO)


def _contract(d: Path) -> None:
    _docx(d / "Supplier agreement.docx", CONTRACT)


def _contract_v2(d: Path) -> None:
    _docx(d / "Supplier agreement v2.docx", CONTRACT_V2)


def _template(d: Path) -> None:
    _docx(d / "Offer letter template.docx", ["Offer letter", "Dear {{name}},",
                                             "We are pleased to offer you the role of {{role}} from {{start_date}}.",
                                             "Your annual salary will be {{salary}}.", "Regards, HR"])


def _report_pdf(d: Path) -> None:
    _pdf(d / "Annual report.pdf", [["Annual report 2025-26", "Revenue grew 18% to Rs 412 crore.",
                                    "Operating margin was 14.2%."],
                                   ["Outlook", "We plan to open 6 new branches in 2026-27.",
                                    "Headcount will grow to 1,850."]])


def _three_pdfs(d: Path) -> None:
    _pdf(d / "Contract A.pdf", [["Service contract A", "Payment within 45 days.", "No penalties apply."]])
    _pdf(d / "Contract B.pdf", [["Service contract B", "Force majeure: neither party is liable for events beyond",
                                 "its reasonable control."]])
    _pdf(d / "Contract C.pdf", [["Service contract C", "Term of 36 months.", "Renewal by mutual consent."]])


def _deck(d: Path) -> None:
    _pptx(d / "Q3 review.pptx", [("Q3 highlights", ["Revenue up 12%", "Two new clients signed"]),
                                 ("Risks", ["Supplier delays in October", "Rupee volatility"]),
                                 ("Next steps", ["Hire 4 engineers", "Launch the Pune office"])])


def _mixed(d: Path) -> None:
    for n in ("scan001.pdf", "scan002.pdf", "budget.xlsx", "photo.jpg", "notes.txt", "minutes.docx"):
        (d / n).write_bytes(b"sample " + n.encode())


def _gst(d: Path) -> None:
    (d / "vendor_a.txt").write_text("Vendor A\nGSTIN: 27AAACA1234A1Z5\n", encoding="utf-8")
    (d / "vendor_b.txt").write_text("Vendor B\nNo tax registration on file.\n", encoding="utf-8")
    (d / "vendor_c.txt").write_text("Vendor C\nAddress: Pune\n", encoding="utf-8")


def _archive(d: Path) -> None:
    import zipfile

    with zipfile.ZipFile(d / "Documents.zip", "w") as z:
        z.writestr("statement-oct.pdf", b"%PDF-1.4 fake")
        z.writestr("statement-nov.pdf", b"%PDF-1.4 fake")
        z.writestr("readme.txt", "read me")


def _reports(d: Path) -> None:
    (d / "Reports").mkdir()
    for n in ("Jan.txt", "Feb.txt", "Mar.txt"):
        (d / "Reports" / n).write_text(f"Report {n}", encoding="utf-8")


FIXTURES: dict[str, Callable[[Path], None]] = {
    "sales": _sales, "monthly": _monthly, "invoices": _invoices, "vendors": _vendors, "contacts": _contacts, "notes": _notes,
    "memo": _memo, "contract": _contract, "contract_v2": _contract_v2, "template": _template,
    "report_pdf": _report_pdf, "three_pdfs": _three_pdfs, "deck": _deck, "mixed": _mixed, "gst": _gst,
    "archive": _archive, "reports": _reports,
}


def build(task: Task, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for f in task.fixtures:
        FIXTURES[f](folder)


# ---------------------------------------------------------------------------
# the tasks
# ---------------------------------------------------------------------------
D = "{dir}"
N = SALES_TOTAL["North"]
UNPAID = [r for r in INVOICES if r[5] == "Unpaid"]
MD_INVOICES = "| Vendor | Amount |\n|---|---|\n" + "\n".join(f"| {r[1]} | {r[3]} |" for r in INVOICES)


def _t(*a, **k) -> Task:
    return Task(*a, **k)


TASKS: list[Task] = [
    # ---- Excel ------------------------------------------------------------
    _t("xl-clean", "excel", "Clean a messy sales sheet",
       f"Clean up {D}/Sales.xlsx: remove duplicate and blank rows and fix numbers stored as text. Save the result as "
       f"{D}/Sales clean.xlsx and keep the original.",
       ["sales"], [{"type": "xlsx_rows", "path": "Sales clean.xlsx", "rows": 20},
                   {"type": "unchanged", "path": "Sales.xlsx"}],
       [[("excel_inspect", {"path": f"{D}/Sales.xlsx"})],
        [("excel_transform", {"path": f"{D}/Sales.xlsx", "ops": [
            {"op": "dropna", "columns": ["Region"]}, {"op": "dedupe"}, {"op": "fix_types", "columns": {"Amount": "number"}}],
            "output_path": f"{D}/Sales clean.xlsx"})]],
       "Removed 1 duplicate and 1 blank row; saved Sales clean.xlsx."),
    _t("xl-totals", "excel", "Totals by region",
       f"Total the Amount by Region in {D}/Sales.xlsx and save the totals to {D}/Totals by region.xlsx.",
       ["sales"], [{"type": "xlsx_contains", "path": "Totals by region.xlsx", "values": ["North", "West"]},
                   {"type": "xlsx_contains", "path": "Totals by region.xlsx", "values": [N]}],
       [[("excel_transform", {"path": f"{D}/Sales.xlsx", "ops": [
           {"op": "dropna", "columns": ["Region"]}, {"op": "dedupe"}, {"op": "fix_types", "columns": {"Amount": "number"}},
           {"op": "groupby", "by": ["Region"], "agg": {"Amount": "sum"}}],
           "output_path": f"{D}/Totals by region.xlsx"})]],
       f"North leads with {N:,}."),
    _t("xl-unpaid", "excel", "Filter unpaid invoices",
       f"From {D}/Invoices.xlsx, list only the unpaid invoices in a new file {D}/Unpaid.xlsx.",
       ["invoices"], [{"type": "xlsx_rows", "path": "Unpaid.xlsx", "rows": len(UNPAID)},
                      {"type": "xlsx_contains", "path": "Unpaid.xlsx", "values": ["INV-102", "INV-108"]}],
       [[("excel_transform", {"path": f"{D}/Invoices.xlsx", "ops": [
           {"op": "filter", "column": "Status", "operator": "eq", "value": "Unpaid"}],
           "output_path": f"{D}/Unpaid.xlsx"})]],
       f"{len(UNPAID)} invoices are unpaid."),
    _t("xl-pivot", "excel", "Live summary sheet",
       f"Add a summary sheet to {D}/Invoices.xlsx with the total Amount per Vendor, using formulas so it stays up to date.",
       ["invoices"], [{"type": "xlsx_sheet", "path": "Invoices.xlsx", "sheet": "Summary"},
                      {"type": "xlsx_formula", "path": "Invoices.xlsx", "sheet": "Summary"}],
       [[("excel_pivot", {"path": f"{D}/Invoices.xlsx", "rows": "Vendor", "values": "Amount", "agg": "sum"})]],
       "Added a Summary sheet with SUMIFS totals per vendor."),
    _t("xl-chart", "excel", "Chart in a workbook",
       f"Add a column chart of revenue and cost by month to {D}/Monthly.xlsx (the data is in A1:C7 of the first sheet).",
       ["monthly"], [{"type": "zip_member", "path": "Monthly.xlsx", "name": "xl/charts/chart1.xml"}],
       [[("excel_add_chart", {"path": f"{D}/Monthly.xlsx", "data_range": "A1:C7", "chart_type": "column"})]],
       "Added a column chart."),
    _t("xl-top5", "excel", "Top five invoices",
       f"Save the five largest invoices by Amount from {D}/Invoices.xlsx, largest first, to {D}/Top 5.xlsx.",
       ["invoices"], [{"type": "xlsx_rows", "path": "Top 5.xlsx", "rows": 5},
                      {"type": "xlsx_cell", "path": "Top 5.xlsx", "row": 2, "column": "Invoice", "value": "INV-107"}],
       [[("excel_transform", {"path": f"{D}/Invoices.xlsx", "ops": [
           {"op": "sort", "by": ["Amount"], "ascending": False}, {"op": "limit", "n": 5}],
           "output_path": f"{D}/Top 5.xlsx"})]],
       "INV-107 (Evergreen IT) is the largest."),
    _t("xl-net", "excel", "Add a calculated column",
       f"In a copy of {D}/Invoices.xlsx saved as {D}/Invoices net.xlsx, add a Net column = Amount - Tax.",
       ["invoices"], [{"type": "xlsx_contains", "path": "Invoices net.xlsx", "values": ["Net", 39360]}],
       [[("excel_transform", {"path": f"{D}/Invoices.xlsx", "ops": [
           {"op": "add_column", "name": "Net", "expr": {"op": "sub", "left": "Amount", "right": "Tax"}}],
           "output_path": f"{D}/Invoices net.xlsx"})]],
       "Added Net."),
    _t("xl-merge", "excel", "Look up a category",
       f"Add each vendor's Category from {D}/Vendors.xlsx to the invoices in {D}/Invoices.xlsx and save as "
       f"{D}/Invoices with category.xlsx.",
       ["invoices", "vendors"], [{"type": "xlsx_contains", "path": "Invoices with category.xlsx",
                                  "values": ["Category", "Transport", "Printing"]},
                                 {"type": "xlsx_rows", "path": "Invoices with category.xlsx", "rows": 8}],
       [[("excel_transform", {"path": f"{D}/Invoices.xlsx", "ops": [
           {"op": "merge", "other_path": f"{D}/Vendors.xlsx", "on": ["Vendor"], "how": "left"}],
           "output_path": f"{D}/Invoices with category.xlsx"})]],
       "Added categories."),
    _t("xl-csv", "excel", "Tidy a CSV into Excel",
       f"Turn {D}/contacts.csv into a tidy Excel file {D}/Contacts.xlsx (trim the extra spaces).",
       ["contacts"], [{"type": "xlsx_rows", "path": "Contacts.xlsx", "rows": 3},
                      {"type": "xlsx_cell", "path": "Contacts.xlsx", "row": 2, "column": "Name", "value": "Asha Rao"}],
       [[("excel_transform", {"path": f"{D}/contacts.csv", "ops": [{"op": "trim"}],
                              "output_path": f"{D}/Contacts.xlsx"})]],
       "Saved Contacts.xlsx."),
    _t("xl-new-table", "excel", "New budget table",
       f"Create {D}/Event budget.xlsx with columns Item and Cost: Venue 85000, Catering 62000, AV 18000, Printing 7500.",
       [], [{"type": "xlsx_contains", "path": "Event budget.xlsx", "values": ["Venue", "Catering", 85000, 7500]},
            {"type": "xlsx_rows", "path": "Event budget.xlsx", "rows": 4, "at_least": True}],
       [[("excel_write_table", {"path": f"{D}/Event budget.xlsx", "columns": ["Item", "Cost"],
                                "rows": [["Venue", 85000], ["Catering", 62000], ["AV", 18000], ["Printing", 7500]]})]],
       "Created the budget (total 172,500)."),
    # ---- Word -------------------------------------------------------------
    _t("wd-minutes", "word", "Minutes from notes",
       f"Turn {D}/Meeting notes.txt into formal minutes with an Action items section, saved as {D}/Minutes.docx.",
       ["notes"], [{"type": "docx_contains", "path": "Minutes.docx", "text": ["Action items", "Ravi", "15 December"]}],
       [[("read_text_file", {"path": f"{D}/Meeting notes.txt"})],
        [("word_create", {"output_path": f"{D}/Minutes.docx", "title": "Weekly ops meeting — minutes",
                          "subtitle": "3 November 2026",
                          "content": "# Decisions\n- Warehouse move confirmed for 15 December\n- Move budget ₹4,50,000\n"
                                     "# Action items\n- Ravi: three transport quotes by Friday\n"
                                     "- Meera: update and send the price list\n"})]],
       "Minutes saved."),
    _t("wd-template", "word", "Fill a letter template",
       f"Fill {D}/Offer letter template.docx for Priya Nair, role Senior Analyst, start date 1 February 2027, salary "
       f"₹18,00,000. Save as {D}/Offer letter - Priya Nair.docx.",
       ["template"], [{"type": "docx_contains", "path": "Offer letter - Priya Nair.docx",
                       "text": ["Priya Nair", "Senior Analyst", "1 February 2027"]},
                      {"type": "docx_not_contains", "path": "Offer letter - Priya Nair.docx", "text": ["{{"]},
                      {"type": "unchanged", "path": "Offer letter template.docx"}],
       [[("word_read", {"path": f"{D}/Offer letter template.docx"})],
        [("word_fill_template", {"template_path": f"{D}/Offer letter template.docx",
                                 "output_path": f"{D}/Offer letter - Priya Nair.docx",
                                 "values": {"name": "Priya Nair", "role": "Senior Analyst",
                                            "start_date": "1 February 2027", "salary": "₹18,00,000"}})]],
       "Letter ready."),
    _t("wd-summary", "word", "Summarise a memo",
       f"What does {D}/Travel memo.docx say about hotel limits?",
       ["memo"], [{"type": "answer_contains", "any": ["6,000", "6000"]}],
       [[("word_read", {"path": f"{D}/Travel memo.docx"})]],
       "Hotels are capped at ₹6,000 per night in metro cities and ₹4,000 elsewhere."),
    _t("wd-policy", "word", "Draft a policy document",
       f"Draft a one-page work-from-home policy with sections Eligibility, Equipment and Security as {D}/WFH policy.docx.",
       [], [{"type": "docx_contains", "path": "WFH policy.docx", "text": ["Eligibility", "Equipment", "Security"]}],
       [[("word_create", {"output_path": f"{D}/WFH policy.docx", "title": "Work-from-home policy",
                          "content": "# Eligibility\nAll confirmed employees may work from home up to two days a week.\n"
                                     "# Equipment\nThe company provides a laptop and headset.\n"
                                     "# Security\nUse the VPN and lock your screen when away.\n"})]],
       "Drafted."),
    _t("wd-from-pdf", "word", "PDF to Word summary",
       f"Read {D}/Annual report.pdf and write a short Word summary of the key numbers to {D}/Report summary.docx.",
       ["report_pdf"], [{"type": "docx_contains", "path": "Report summary.docx", "text": ["412", "18%"]}],
       [[("pdf_extract_text", {"path": f"{D}/Annual report.pdf"})],
        [("word_create", {"output_path": f"{D}/Report summary.docx", "title": "Annual report — key numbers",
                          "content": "- Revenue grew 18% to Rs 412 crore\n- Operating margin 14.2%\n"
                                     "- 6 new branches planned; headcount to 1,850\n"})]],
       "Summary saved."),
    _t("wd-table", "word", "Word table from Excel",
       f"Make a Word document {D}/Invoice list.docx with a table of every vendor and amount from {D}/Invoices.xlsx.",
       ["invoices"], [{"type": "docx_contains", "path": "Invoice list.docx", "text": ["Evergreen IT", "Coral Print House"]}],
       [[("excel_inspect", {"path": f"{D}/Invoices.xlsx"})],
        [("word_create", {"output_path": f"{D}/Invoice list.docx", "title": "Invoice list", "content": MD_INVOICES})]],
       "Done."),
    _t("wd-letter", "word", "Customer letter",
       f"Write an apology letter to Coral Print House for the late payment of INV-108, saved as {D}/Apology letter.docx.",
       [], [{"type": "docx_contains", "path": "Apology letter.docx", "text": ["INV-108", "Coral Print House"]}],
       [[("word_create", {"output_path": f"{D}/Apology letter.docx", "title": "Late payment of INV-108",
                          "content": "Dear Coral Print House team,\n\nWe apologise for the late payment of invoice "
                                     "INV-108. It has now been released.\n\nRegards,\nAccounts"})]],
       "Letter saved."),
    # ---- PDF --------------------------------------------------------------
    _t("pdf-read", "pdf", "Find a number in a PDF",
       f"What revenue does {D}/Annual report.pdf report?",
       ["report_pdf"], [{"type": "answer_contains", "any": ["412"]}],
       [[("pdf_extract_text", {"path": f"{D}/Annual report.pdf"})]], "Revenue was Rs 412 crore (up 18%)."),
    _t("pdf-page", "pdf", "Read one page",
       f"What does page 2 of {D}/Annual report.pdf say about headcount?",
       ["report_pdf"], [{"type": "answer_contains", "any": ["1,850", "1850"]}],
       [[("pdf_extract_text", {"path": f"{D}/Annual report.pdf", "pages": "2"})]], "Headcount will grow to 1,850."),
    _t("pdf-which", "pdf", "Which PDF mentions a clause",
       f"Which of the contracts in {D} has a force majeure clause?",
       ["three_pdfs"], [{"type": "answer_contains", "any": ["Contract B"]}],
       [[("search_files", {"root": D, "content_query": "force majeure"})]], "Contract B.pdf has it."),
    _t("pdf-report", "pdf", "PDF report from Excel",
       f"Make a PDF report {D}/Sales report.pdf with the total sales per region from {D}/Sales.xlsx.",
       ["sales"], [{"type": "pdf_contains", "path": "Sales report.pdf", "text": ["North", "West"]}],
       [[("excel_inspect", {"path": f"{D}/Sales.xlsx"})],
        [("pdf_create_report", {"output_path": f"{D}/Sales report.pdf", "title": "Sales by region",
                                "content": "| Region | Total |\n|---|---|\n" + "\n".join(
                                    f"| {r} | {v} |" for r, v in SALES_TOTAL.items())})]],
       "Report saved."),
    _t("pdf-invoices", "pdf", "PDF of unpaid invoices",
       f"Create {D}/Unpaid invoices.pdf listing the unpaid invoices from {D}/Invoices.xlsx.",
       ["invoices"], [{"type": "pdf_contains", "path": "Unpaid invoices.pdf", "text": ["INV-102", "INV-105"]}],
       [[("excel_inspect", {"path": f"{D}/Invoices.xlsx"})],
        [("pdf_create_report", {"output_path": f"{D}/Unpaid invoices.pdf", "title": "Unpaid invoices",
                                "content": "| Invoice | Vendor | Amount |\n|---|---|---|\n" + "\n".join(
                                    f"| {r[0]} | {r[1]} | {r[3]} |" for r in UNPAID)})]],
       "Saved."),
    _t("pdf-outlook", "pdf", "Summarise a PDF's plans",
       f"Summarise the outlook in {D}/Annual report.pdf in one sentence.",
       ["report_pdf"], [{"type": "answer_contains", "any": ["6 new branches", "six new branches", "branches"]}],
       [[("pdf_extract_text", {"path": f"{D}/Annual report.pdf"})]],
       "The company plans 6 new branches in 2026-27 and to grow headcount to 1,850."),
    # ---- PowerPoint -------------------------------------------------------
    _t("ppt-notes", "ppt", "Deck from meeting notes",
       f"Make a short slide deck {D}/Ops update.pptx from {D}/Meeting notes.txt (decisions, actions, next meeting).",
       ["notes"], [{"type": "pptx_slides", "path": "Ops update.pptx", "min": 3},
                   {"type": "pptx_contains", "path": "Ops update.pptx", "text": ["15 December"]}],
       [[("read_text_file", {"path": f"{D}/Meeting notes.txt"})],
        [("ppt_create", {"output_path": f"{D}/Ops update.pptx", "title": "Ops update", "slides": [
            {"title": "Decisions", "bullets": ["Warehouse move on 15 December", "Budget ₹4,50,000"]},
            {"title": "Actions", "bullets": ["Ravi: transport quotes by Friday", "Meera: price list"]},
            {"title": "Next meeting", "bullets": ["10 November"]}]})]],
       "Deck saved."),
    _t("ppt-chart", "ppt", "Deck with a chart",
       f"Create {D}/Sales by region.pptx with one chart slide of the total sales per region in {D}/Sales.xlsx.",
       ["sales"], [{"type": "zip_member", "path": "Sales by region.pptx", "name": "ppt/charts/chart*.xml"}],
       [[("excel_inspect", {"path": f"{D}/Sales.xlsx"})],
        [("ppt_create", {"output_path": f"{D}/Sales by region.pptx", "title": "Sales by region", "slides": [
            {"title": "Total sales", "chart": {"type": "column", "categories": REGIONS,
                                               "series": [{"name": "Sales", "values": [SALES_TOTAL[r] for r in REGIONS]}]}}]})]],
       "Saved."),
    _t("ppt-read", "ppt", "Summarise a deck",
       f"What risks are listed in {D}/Q3 review.pptx?",
       ["deck"], [{"type": "answer_contains", "any": ["Supplier delays"]}],
       [[("ppt_read", {"path": f"{D}/Q3 review.pptx"})]], "Supplier delays in October and rupee volatility."),
    _t("ppt-table", "ppt", "Deck with a table",
       f"Make {D}/Unpaid.pptx with a table slide of the unpaid invoices in {D}/Invoices.xlsx.",
       ["invoices"], [{"type": "pptx_contains", "path": "Unpaid.pptx", "text": ["INV-105", "Delta Facility Services"]}],
       [[("excel_inspect", {"path": f"{D}/Invoices.xlsx"})],
        [("ppt_create", {"output_path": f"{D}/Unpaid.pptx", "title": "Unpaid invoices", "slides": [
            {"title": "Unpaid", "kind": "table", "table": {"columns": ["Invoice", "Vendor", "Amount"],
                                                           "rows": [[r[0], r[1], r[3]] for r in UNPAID]}}]})]],
       "Saved."),
    _t("ppt-notes2", "ppt", "Speaker notes",
       f"Create {D}/Townhall.pptx with two slides (Wins, Plans) and speaker notes on each.",
       [], [{"type": "pptx_slides", "path": "Townhall.pptx", "min": 2},
            {"type": "pptx_contains", "path": "Townhall.pptx", "text": ["Wins", "Plans"], "notes": True}],
       [[("ppt_create", {"output_path": f"{D}/Townhall.pptx", "title": "Townhall", "slides": [
           {"title": "Wins", "bullets": ["Two new clients"], "notes": "Thank the sales team for the Wins."},
           {"title": "Plans", "bullets": ["Pune office"], "notes": "Plans: Pune opens in March."}]})]],
       "Saved."),
    # ---- files and folders ------------------------------------------------
    _t("fs-count", "files", "Count files",
       f"How many PDF files are in {D}?",
       ["mixed"], [{"type": "answer_contains", "any": ["2", "two"]}],
       [[("list_dir", {"path": D, "pattern": "*.pdf"})]], "There are 2 PDF files."),
    _t("fs-organize", "files", "Sort a folder by type",
       f"Sort the files in {D} into sub-folders by file type.",
       ["mixed"], [{"type": "not_exists", "path": "scan001.pdf"}, {"type": "glob", "pattern": "*/scan001.pdf"},
                   {"type": "glob", "pattern": "*/budget.xlsx"}],
       [[("organize_files", {"root": D, "rule": "by_extension", "dry_run": True})],
        [("organize_files", {"root": D, "rule": "by_extension", "dry_run": False})]],
       "Sorted 6 files."),
    _t("fs-rename", "files", "Rename a scan",
       f"Rename {D}/scan001.pdf to 'Invoice Acme March.pdf'.",
       ["mixed"], [{"type": "glob", "pattern": "Invoice Acme March.pdf"}, {"type": "not_exists", "path": "scan001.pdf"}],
       [[("rename_path", {"path": f"{D}/scan001.pdf", "new_name": "Invoice Acme March.pdf"})]], "Renamed."),
    _t("fs-folders", "files", "Folder structure",
       f"Create folders Q1/Jan, Q1/Feb and Q1/Mar inside {D}.",
       [], [{"type": "glob", "pattern": "Q1/Jan"}, {"type": "glob", "pattern": "Q1/Feb"},
            {"type": "glob", "pattern": "Q1/Mar"}],
       [[("create_folder", {"path": f"{D}/Q1/Jan"}), ("create_folder", {"path": f"{D}/Q1/Feb"}),
         ("create_folder", {"path": f"{D}/Q1/Mar"})]], "Created."),
    _t("fs-zip", "files", "Zip a folder",
       f"Zip the {D}/Reports folder into {D}/Reports.zip.",
       ["reports"], [{"type": "zip_member", "path": "Reports.zip", "name": "*Feb.txt"}],
       [[("zip_create", {"paths": [f"{D}/Reports"], "output_path": f"{D}/Reports.zip"})]], "Zipped."),
    _t("fs-unzip", "files", "Extract only PDFs",
       f"Extract only the PDF files from {D}/Documents.zip into {D}/Statements.",
       ["archive"], [{"type": "glob", "pattern": "Statements/statement-oct.pdf"},
                     {"type": "not_exists", "path": "Statements/readme.txt"}],
       [[("zip_extract", {"path": f"{D}/Documents.zip", "dest_dir": f"{D}/Statements", "members": ["*.pdf"]})]],
       "Extracted 2 PDFs."),
    _t("fs-copy", "files", "Copy to an archive folder",
       f"Copy {D}/budget.xlsx into a new folder {D}/Archive, keeping the original.",
       ["mixed"], [{"type": "glob", "pattern": "Archive/budget.xlsx"}, {"type": "unchanged", "path": "budget.xlsx"}],
       [[("create_folder", {"path": f"{D}/Archive"})], [("copy_path", {"src": f"{D}/budget.xlsx", "dest": f"{D}/Archive"})]],
       "Copied."),
    _t("fs-search", "files", "Find text in files",
       f"Which vendor file in {D} has a GSTIN?",
       ["gst"], [{"type": "answer_contains", "any": ["vendor_a"]}],
       [[("search_files", {"root": D, "content_query": "GSTIN"})]], "vendor_a.txt has the GSTIN."),
    _t("fs-checklist", "files", "Write a checklist file",
       f"Write a month-end checklist (bank reconciliation, accruals, GST filing) to {D}/Checklist.txt.",
       [], [{"type": "text_contains", "path": "Checklist.txt", "text": ["reconciliation", "GST"]}],
       [[("write_text_file", {"path": f"{D}/Checklist.txt",
                              "content": "Month-end checklist\n- Bank reconciliation\n- Accruals\n- GST filing\n"})]],
       "Saved."),
    # ---- analysis ---------------------------------------------------------
    _t("an-size", "analysis", "Describe a sheet",
       f"How many data rows and which columns does {D}/Invoices.xlsx have?",
       ["invoices"], [{"type": "answer_contains", "any": ["8"]}, {"type": "answer_contains", "any": ["Vendor"]}],
       [[("excel_inspect", {"path": f"{D}/Invoices.xlsx"})]],
       "8 rows; columns Invoice, Vendor, Date, Amount, Tax, Status."),
    _t("an-topvendor", "analysis", "Top vendor by spend",
       f"Which vendor has the highest total Amount in {D}/Invoices.xlsx?",
       ["invoices"], [{"type": "answer_contains", "any": ["Evergreen"]}],
       [[("excel_transform", {"path": f"{D}/Invoices.xlsx", "ops": [
           {"op": "groupby", "by": ["Vendor"], "agg": {"Amount": "sum"}}, {"op": "sort", "by": ["Amount"], "ascending": False},
           {"op": "limit", "n": 1}]})]],
       "Evergreen IT (₹2,10,000)."),
    _t("an-unpaid-total", "analysis", "Outstanding amount",
       f"What is the total Amount of unpaid invoices in {D}/Invoices.xlsx?",
       ["invoices"], [{"type": "answer_contains", "any": [f"{sum(r[3] for r in UNPAID):,}",
                                                           str(sum(r[3] for r in UNPAID)), "2,11,800"]}],
       [[("excel_transform", {"path": f"{D}/Invoices.xlsx", "ops": [
           {"op": "filter", "column": "Status", "operator": "eq", "value": "Unpaid"}, {"op": "total_row"}]})]],
       f"Unpaid total: {sum(r[3] for r in UNPAID):,}."),
    _t("an-python", "analysis", "Average per rep with Python",
       f"Using {D}/Invoices.xlsx, compute the average invoice Amount per Status with Python and print it.",
       ["invoices"], [{"type": "answer_contains", "any": ["Paid", "Unpaid"]}, {"type": "tool_used", "name": "run_python"}],
       [[("run_python", {"code": "df = pd.read_excel(INPUTS[0]); print(df.groupby('Status')['Amount'].mean().round(0))",
                         "inputs": [f"{D}/Invoices.xlsx"], "output_folder": f"{D}/Python output"})]],
       "Paid average 79,300; Unpaid average 52,950."),
    _t("an-chart", "analysis", "Chart image",
       f"Draw a bar chart of Amount by Vendor from {D}/Invoices.xlsx as a PNG in {D}/Charts.",
       ["invoices"], [{"type": "glob", "pattern": "Charts/*.png"}],
       [[("run_python", {"code": "df = pd.read_excel(INPUTS[0]); df.groupby('Vendor')['Amount'].sum().plot.bar(); "
                                 "plt.tight_layout(); plt.savefig('amount_by_vendor.png'); print('saved')",
                         "inputs": [f"{D}/Invoices.xlsx"], "output_folder": f"{D}/Charts"})]],
       "Saved amount_by_vendor.png."),
    # ---- review and compare -----------------------------------------------
    _t("rv-compare", "review", "What changed in a contract",
       f"Compare {D}/Supplier agreement.docx with {D}/Supplier agreement v2.docx and list what changed.",
       ["contract", "contract_v2"], [{"type": "answer_contains", "any": ["60 days"]},
                                     {"type": "answer_contains", "any": ["24 months"]}],
       [[("compare_documents", {"old_path": f"{D}/Supplier agreement.docx", "new_path": f"{D}/Supplier agreement v2.docx"})]],
       "Term 12 → 24 months; notice 30 → 60 days; liability now capped."),
    _t("rv-redline", "review", "Redline document",
       f"Make a redline of the changes between {D}/Supplier agreement.docx and {D}/Supplier agreement v2.docx as "
       f"{D}/Redline.docx.",
       ["contract", "contract_v2"], [{"type": "glob", "pattern": "Redline.docx"}],
       [[("compare_documents", {"old_path": f"{D}/Supplier agreement.docx", "new_path": f"{D}/Supplier agreement v2.docx",
                                "output_path": f"{D}/Redline.docx"})]],
       "Redline saved."),
    _t("rv-tracked", "review", "Tracked changes",
       f"Review {D}/Supplier agreement.docx: change the termination notice to 60 days as a tracked change and add a "
       f"comment asking to cap liability.",
       ["contract"], [{"type": "zip_text", "path": "Supplier agreement (reviewed).docx", "name": "word/document.xml",
                       "text": ["w:ins", "60 days"]},
                      {"type": "zip_member", "path": "Supplier agreement (reviewed).docx", "name": "word/comments.xml"},
                      {"type": "unchanged", "path": "Supplier agreement.docx"}],
       [[("word_read", {"path": f"{D}/Supplier agreement.docx"})],
        [("word_review", {"path": f"{D}/Supplier agreement.docx", "changes": [
            {"find": "30 days notice", "replace": "60 days notice"},
            {"find": "Liability is unlimited for both parties.", "comment": "Please cap liability at 12 months' fees."}]})]],
       "Reviewed copy saved."),
    _t("rv-diff-pdf", "review", "Spot the differences in terms",
       f"Does {D}/Supplier agreement v2.docx change the governing law compared with {D}/Supplier agreement.docx?",
       ["contract", "contract_v2"], [{"type": "answer_contains", "any": ["no", "unchanged", "same", "not change"]}],
       [[("compare_documents", {"old_path": f"{D}/Supplier agreement.docx", "new_path": f"{D}/Supplier agreement v2.docx"})]],
       "No — the governing law (India) is unchanged."),
    _t("rv-comment-only", "review", "Comments only",
       f"Add a comment to the payment clause of {D}/Supplier agreement.docx asking for 45 days; do not change the text.",
       ["contract"], [{"type": "zip_member", "path": "Supplier agreement (reviewed).docx", "name": "word/comments.xml"},
                      {"type": "docx_contains", "path": "Supplier agreement (reviewed).docx",
                       "text": ["payable within 30 days"]}],
       [[("word_review", {"path": f"{D}/Supplier agreement.docx", "changes": [
           {"find": "Invoices are payable within 30 days of receipt.", "comment": "Can we agree 45 days?"}]})]],
       "Comment added."),
    # ---- writing ----------------------------------------------------------
    _t("wr-reply", "writing", "Draft a reply",
       f"Draft a short email reply to Ravi confirming the transport quotes are due Friday; save it as {D}/Reply to Ravi.txt.",
       [], [{"type": "text_contains", "path": "Reply to Ravi.txt", "text": ["Ravi", "Friday"]}],
       [[("write_text_file", {"path": f"{D}/Reply to Ravi.txt",
                              "content": "Hi Ravi,\n\nThanks — please send the three transport quotes by Friday.\n\nAsha"})]],
       "Draft saved."),
    _t("wr-bullets", "writing", "Five-bullet summary",
       f"Summarise {D}/Meeting notes.txt in at most five bullets.",
       ["notes"], [{"type": "answer_contains", "any": ["15 December"]}, {"type": "answer_contains", "any": ["Ravi"]}],
       [[("read_text_file", {"path": f"{D}/Meeting notes.txt"})]],
       "- Warehouse move on 15 December\n- Ravi: quotes by Friday\n- Meera: price list\n- Budget ₹4,50,000\n"
       "- Next meeting 10 November"),
    _t("wr-agenda", "writing", "Meeting agenda",
       f"Prepare an agenda for the 10 November ops meeting as {D}/Agenda.docx, based on {D}/Meeting notes.txt.",
       ["notes"], [{"type": "docx_contains", "path": "Agenda.docx", "text": ["10 November", "quotes"]}],
       [[("read_text_file", {"path": f"{D}/Meeting notes.txt"})],
        [("word_create", {"output_path": f"{D}/Agenda.docx", "title": "Ops meeting — 10 November",
                          "content": "1. Transport quotes (Ravi)\n2. Price list (Meera)\n3. Warehouse move plan\n"})]],
       "Agenda saved."),
    _t("wr-status", "writing", "Status update",
       f"Write a short status update on unpaid invoices from {D}/Invoices.xlsx to {D}/Status.md.",
       ["invoices"], [{"type": "text_contains", "path": "Status.md", "text": ["INV-102"]}],
       [[("excel_inspect", {"path": f"{D}/Invoices.xlsx"})],
        [("write_text_file", {"path": f"{D}/Status.md",
                              "content": "# Unpaid invoices\n" + "\n".join(f"- {r[0]} {r[1]}: {r[3]}" for r in UNPAID)})]],
       "Saved."),
    _t("wr-memo-faq", "writing", "FAQ from a memo",
       f"Turn {D}/Travel memo.docx into a short FAQ document {D}/Travel FAQ.docx.",
       ["memo"], [{"type": "docx_contains", "path": "Travel FAQ.docx", "text": ["14 days"]},
                  {"type": "unchanged", "path": "Travel memo.docx"}],
       [[("word_read", {"path": f"{D}/Travel memo.docx"})],
        [("word_create", {"output_path": f"{D}/Travel FAQ.docx", "title": "Travel policy FAQ",
                          "content": "# How early must I book flights?\nAt least 14 days ahead.\n"
                                     "# What is the hotel limit?\n₹6,000 per night in metros, ₹4,000 elsewhere.\n"})]],
       "FAQ saved."),
    _t("wr-email-list", "writing", "Contact list",
       f"List the e-mail addresses in {D}/contacts.csv, one per line, in {D}/Emails.txt.",
       ["contacts"], [{"type": "text_contains", "path": "Emails.txt", "text": ["asha@acme.example", "meera@acme.example"]}],
       [[("read_text_file", {"path": f"{D}/contacts.csv"})],
        [("write_text_file", {"path": f"{D}/Emails.txt",
                              "content": "asha@acme.example\nravi@acme.example\nmeera@acme.example\n"})]],
       "Saved."),
]


def by_id() -> dict[str, Task]:
    return {t.id: t for t in TASKS}
