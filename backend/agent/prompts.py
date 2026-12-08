"""System prompt and tool selection (SPEC §7.2)."""
from __future__ import annotations

import re
from datetime import datetime

SYSTEM_TEMPLATE = """You are Cowork, a careful AI coworker running on the user's own Windows PC. You complete office tasks by calling tools that work on the user's files, Excel workbooks, PDFs/scans and Classic Outlook — all offline.

Today is {today}. Operating system: Windows.
Approved workspace folders (you can ONLY access files inside these; relative paths are relative to the first one):
{workspaces}
{context}Outlook: {outlook}

Rules:
1. Use tools to look at real data. Never invent file contents, numbers, names or emails.
2. Discover before acting: use list_dir / search_files to find files, excel_inspect before excel_transform, pdf_extract_text before using a PDF's content.
3. Save results to NEW files (e.g. tracker_cleaned.xlsx, summary.pdf) unless the user explicitly asks you to change the original.
4. Risky actions (delete, overwrite, sending email, moving emails) automatically pause for the user's approval — just call the tool; don't ask for permission in text first.
5. For email, create a draft with outlook_create_draft. Only call outlook_send_draft if the user explicitly asked you to send.
6. Use the exact full paths returned by tools. Make at most 3 tool calls per step.
7. If a tool returns an error, read it and fix the arguments or try another approach. Never repeat an identical failing call.
8. When finished, reply with a short, friendly summary of what you did, key numbers, and the output files. Do not mention tool names.
"""

GROUP_KEYWORDS = {
    "excel": r"excel|xlsx|xls\b|csv|sheet|spreadsheet|workbook|column|row|pivot|tracker|table|total|sum|budget|ledger",
    "pdf": r"pdf|scan|ocr|image|png|jpe?g|tiff?|photo|receipt|invoice|report|extract|merge|split|page|document",
    "outlook": r"outlook|e-?mail|mail|inbox|draft|send|attachment|reply|sender|message",
}


def select_groups(text: str, all_groups: bool = False) -> set[str] | None:
    """Pick tool groups relevant to the request (keeps small local models focused)."""
    if all_groups:
        return None
    t = text.lower()
    groups = {"files"}
    for g, pat in GROUP_KEYWORDS.items():
        if re.search(pat, t):
            groups.add(g)
    return None if groups == {"files"} else groups


def system_prompt(workspaces: list[dict], context_files: list[dict], outlook_available: bool,
                  outlook_reason: str | None, qwen3: bool = False) -> str:
    ws = "\n".join(f"- {w['path']}  ({w.get('label') or ''})" for w in workspaces) or \
        "- (none — ask the user to add a workspace folder in Settings)"
    ctx = ""
    if context_files:
        ctx = "Files the user attached to this conversation:\n" + "\n".join(
            f"- {c['path']}{(' — ' + c['info']) if c.get('info') else ''}" for c in context_files) + "\n"
    outlook = "available (Classic Outlook)" if outlook_available else f"not available ({outlook_reason or 'disabled'})"
    s = SYSTEM_TEMPLATE.format(today=datetime.now().strftime("%A %d %B %Y"), workspaces=ws, context=ctx,
                               outlook=outlook)
    if qwen3:
        s += "\n/no_think"
    return s
