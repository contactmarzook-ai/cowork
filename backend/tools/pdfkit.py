"""PDF access for Star Desk (SPEC §6.4, §41.1): reading and rendering with pypdfium2, merge/split with pypdf.

PyMuPDF (AGPL-3.0) is not used anywhere. pypdfium2 (Apache-2.0 / BSD-3-Clause, PDFium) renders pages, makes
thumbnails, extracts the text layer and finds image objects (scan detection); pypdf (BSD-3-Clause) combines and
splits documents; pdfplumber (MIT) stays for tables.
"""
from __future__ import annotations

import base64
import io
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from core.errors import ValidationFailed

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


@contextmanager
def open_pdf(path: Path | str) -> Iterator:
    """Open a PDF with pypdfium2; password-protected or broken files raise ValidationFailed."""
    import pypdfium2 as pdfium

    name = Path(path).name
    try:
        doc = pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower():
            raise ValidationFailed(f"{name} is password-protected") from e
        raise ValidationFailed(f"{name} could not be opened as a PDF ({e})") from e
    try:
        yield doc
    finally:
        doc.close()


def page_count(path: Path | str) -> int:
    with open_pdf(path) as doc:
        return len(doc)


def page_text(page) -> str:
    tp = page.get_textpage()
    try:
        return tp.get_text_bounded() or ""
    finally:
        tp.close()


def page_texts(path: Path | str, limit: int | None = None) -> list[str]:
    with open_pdf(path) as doc:
        n = len(doc) if limit is None else min(limit, len(doc))
        out = []
        for i in range(n):
            page = doc[i]
            try:
                out.append(page_text(page))
            finally:
                page.close()
        return out


def image_objects(page) -> int:
    """How many image objects the page draws (a scanned page is usually one big image)."""
    import pypdfium2.raw as raw

    return sum(1 for _ in page.get_objects(filter=(raw.FPDF_PAGEOBJ_IMAGE,), max_depth=2))


def looks_scanned(page, min_chars: int) -> bool:
    """OCR the page when it has (almost) no text layer, or only a little text over an image — e.g. a scan with
    a typed header or a stamp. 'auto' OCR still keeps whichever text is longer."""
    chars = len(re.sub(r"\s", "", page_text(page)))
    if chars < min_chars:
        return True
    return chars < 4 * min_chars and image_objects(page) > 0


def render(page, dpi: int):
    """Render a page to an RGB PIL image."""
    bitmap = page.render(scale=dpi / 72)
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()


def thumbnails(path: Path | str, n: int = 3, dpi: int = 60) -> tuple[int, list[str]]:
    with open_pdf(path) as doc:
        thumbs = []
        for i in range(min(n, len(doc))):
            page = doc[i]
            try:
                buf = io.BytesIO()
                render(page, dpi).save(buf, "PNG", optimize=True)
            finally:
                page.close()
            thumbs.append("data:image/png;base64," + base64.b64encode(buf.getvalue()).decode())
        return len(doc), thumbs


# ---------------------------------------------------------------------------
# writing (pypdf)
# ---------------------------------------------------------------------------
def image_to_pdf_bytes(path: Path) -> bytes:
    from PIL import Image, ImageSequence

    with Image.open(path) as im:
        frames = [f.convert("RGB") for f in ImageSequence.Iterator(im)]
    buf = io.BytesIO()
    frames[0].save(buf, "PDF", resolution=150, save_all=len(frames) > 1, append_images=frames[1:])
    return buf.getvalue()


def merged_writer(paths: list[Path]):
    """A pypdf writer with every PDF and image appended in order."""
    from pypdf import PdfReader, PdfWriter

    out = PdfWriter()
    for src in paths:
        if src.suffix.lower() in IMAGE_EXT:
            out.append(PdfReader(io.BytesIO(image_to_pdf_bytes(src))))
        else:
            reader = PdfReader(str(src))
            if reader.is_encrypted:
                raise ValidationFailed(f"{src.name} is password-protected")
            out.append(reader)
    return out


def split_writer(reader, pages: list[int]):
    from pypdf import PdfWriter

    out = PdfWriter()
    for i in pages:
        out.add_page(reader.pages[i])
    return out


def save_writer(writer, dest: Path) -> int:
    """Write atomically (tmp + replace); returns the page count."""
    writer.compress_identical_objects(remove_identicals=True, remove_orphans=True)
    tmp = dest.with_name(dest.name + ".tmp")
    with open(tmp, "wb") as f:
        writer.write(f)
    os.replace(tmp, dest)
    return len(writer.pages)
