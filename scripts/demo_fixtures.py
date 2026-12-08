#!/usr/bin/env python3
"""Build the Finance_Demo workspace for the demo recording (scripts/record_demo.mjs):
two *scanned* invoices (image-only PDFs, so the app really runs OCR) and tracker.xlsx.

    python scripts/demo_fixtures.py <work-dir>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from PIL import Image, ImageDraw, ImageFilter, ImageFont

INVOICES = [
    ("invoice_acme_INV-1042.pdf", ["ACME Supplies Pvt Ltd", "TAX INVOICE", "Invoice No: INV-1042",
                                   "Date: 02 Dec 2026", "Office chairs x 25", "Total: 48,250.00"]),
    ("invoice_globex_GX-7781.pdf", ["Globex Logistics", "INVOICE", "Invoice No: GX-7781", "Date: 04 Dec 2026",
                                    "Freight Mumbai - Pune", "Total: 112,600.00"]),
]
TRACKER = [
    ["Vendor", "Invoice No", "Date", "Amount", "Status"],
    ["Initech Software", "IN-0990", "2026-11-18", 23400.0, "Paid"],
    ["Umbrella Facilities", "UF-311", "2026-11-25", 61875.0, "Paid"],
    ["Stark Electricals", "SE-2207", "2026-11-29", 15990.0, "Pending"],
]


def font(size: int):
    for cand in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf",
                 "/System/Library/Fonts/Supplemental/Arial.ttf"):
        if Path(cand).exists():
            return ImageFont.truetype(cand, size)
    return ImageFont.load_default(size=size)


def scanned_pdf(path: Path, lines: list[str]) -> None:
    im = Image.new("RGB", (1240, 1754), (250, 249, 244))  # A4 @150 dpi, off-white paper
    d = ImageDraw.Draw(im)
    y = 140
    for i, line in enumerate(lines):
        d.text((120, y), line, fill=(25, 25, 25), font=font(58 if i == 0 else 46))
        y += 120 if i else 150
    d.rectangle((110, y + 20, 1130, y + 24), fill=(60, 60, 60))
    im = im.rotate(0.6, fillcolor=(250, 249, 244)).filter(ImageFilter.GaussianBlur(0.6))  # a slightly skewed scan
    im.save(path, "PDF", resolution=150)


def main(work: Path) -> None:
    ws = work / "Finance_Demo"
    ws.mkdir(parents=True, exist_ok=True)
    for name, lines in INVOICES:
        scanned_pdf(ws / name, lines)
    wb = Workbook()
    sh = wb.active
    sh.title = "Invoices"
    for r in TRACKER:
        sh.append(r)
    for c in sh[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E79")
    for col, w in zip("ABCDE", (22, 14, 12, 12, 10)):
        sh.column_dimensions[col].width = w
    wb.save(ws / "tracker.xlsx")
    print(json.dumps({"workspace": str(ws.resolve())}))


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "demo/.work"))
