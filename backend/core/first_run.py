"""First-run experience (SPEC §33.3): a sample workspace and a guided first task, so a new user sees a real
result within two minutes. Everything is generated locally; nothing is downloaded."""
from __future__ import annotations

import random
from pathlib import Path

SAMPLE_NAME = "Star Desk sample"
SALES = "Sales Q3 2026.xlsx"
NOTES = "Team meeting notes.txt"
CONTRACT = "Supplier agreement.docx"

FIRST_TASKS = [
    {"id": "clean", "title": "Clean a messy spreadsheet",
     "prompt": f"Clean up '{SALES}' (remove duplicate and blank rows, fix the numbers) and save the total sales "
               "by region to a new Excel file.",
     "expect": "A new Excel file with the totals by region", "minutes": 1},
    {"id": "minutes", "title": "Meeting notes → minutes",
     "prompt": f"Turn '{NOTES}' into tidy meeting minutes with decisions and an action-item table, as a Word "
               "document.", "expect": "A formatted Word document", "minutes": 1},
    {"id": "review", "title": "Review a contract",
     "prompt": f"Review '{CONTRACT}': list the risky clauses and suggest safer wording.",
     "expect": "A short list of risky clauses", "minutes": 1},
]


def default_location() -> Path:
    home = Path.home()
    docs = home / "Documents"
    return (docs if docs.is_dir() else home) / SAMPLE_NAME


def _sales(path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    rnd = random.Random(7)
    wb = Workbook()
    ws = wb.active
    ws.title = "Sales"
    ws.append(["Region", "Sales rep", "Month", "Amount"])
    for c in ws[1]:
        c.font = Font(bold=True)
    reps = {"North": ["Asha", "Ravi"], "South": ["Meera", "Karthik"], "West": ["Joel", "Priya"]}
    rows = []
    for month in ("Jul", "Aug", "Sep"):
        for region, people in reps.items():
            for rep in people:
                rows.append([region, rep, month, rnd.randrange(18, 60) * 1000])
    rows.insert(5, list(rows[4]))            # a duplicate row
    rows.insert(9, [None, None, None, None])  # a blank row
    rows[11][3] = f"{rows[11][3]:,}"          # a number stored as text
    rows[14][0] = " north "                    # inconsistent spelling
    for r in rows:
        ws.append(r)
    ws.column_dimensions["B"].width = 14
    wb.save(path)


def _notes(path: Path) -> None:
    path.write_text(
        "Team sync — 2 Sept\n"
        "present: Asha, Ravi, Meera, Joel\n\n"
        "- Q3 sales are ahead of plan in North, West is behind (Joel to check the pipeline)\n"
        "- decided: move the product launch to 15 October\n"
        "- Meera will send the updated price list to all reps by Friday\n"
        "- budget for the trade fair approved (2.5 lakh)\n"
        "- Ravi: book the venue for the customer meet, before 20 Sept\n"
        "- next sync in two weeks\n", encoding="utf-8")


def _contract(path: Path) -> None:
    import docx

    d = docx.Document()
    d.add_heading("Supplier Agreement", 0)
    for text in (
        "1. Term. This Agreement starts on the Effective Date and renews automatically every twelve (12) months "
        "unless cancelled.",
        "2. Termination. The Supplier may terminate at any time without notice. The Customer may terminate with "
        "ninety (90) days written notice.",
        "3. Liability. The Customer accepts unlimited liability for any loss suffered by the Supplier.",
        "4. Payment. Invoices are payable within 7 days. Late payments carry interest of 3% per month.",
        "5. Confidentiality. Both parties keep the other party's information confidential for two (2) years.",
    ):
        d.add_paragraph(text)
    d.save(str(path))


def create_sample(target: Path | None = None) -> dict:
    """Create (or refresh missing files in) the sample folder; existing files are never overwritten."""
    folder = Path(target) if target else default_location()
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for name, make in ((SALES, _sales), (NOTES, _notes), (CONTRACT, _contract)):
        p = folder / name
        if not p.exists():
            make(p)
            made.append(name)
    readme = folder / "About this folder.txt"
    if not readme.exists():
        readme.write_text("Sample files to try Star Desk with. Change or delete them freely — Star Desk backs up "
                          "every file before it changes it, and Undo puts it back.\n", encoding="utf-8")
        made.append(readme.name)
    return {"path": str(folder), "created": made, "files": sorted(p.name for p in folder.iterdir() if p.is_file()),
            "first_tasks": FIRST_TASKS}
