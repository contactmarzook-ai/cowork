from reportlab.pdfgen import canvas

from tests.conftest import text_image
from tools.base import execute_call
from tools.pdf_ocr import markdown_to_blocks, parse_pages


def run(ctx, name, **args):
    return execute_call(ctx, name, args)


def digital_pdf(path, pages):
    c = canvas.Canvas(str(path))
    for text in pages:
        c.setFont("Helvetica", 12)
        c.drawString(72, 770, text)
        c.showPage()
    c.save()
    return path


def scanned_pdf(path, img_path):
    """An image-only PDF page (what a scanner produces)."""
    c = canvas.Canvas(str(path), pagesize=(842, 595))
    c.drawImage(str(img_path), 0, 0, width=842, height=595)
    c.showPage()
    c.save()
    return path


def test_parse_pages():
    assert parse_pages("1-3,5", 10) == [0, 1, 2, 4]
    assert parse_pages("8-", 10) == [7, 8, 9]
    assert parse_pages(None, 3) == [0, 1, 2]
    assert parse_pages("2,2,20", 3) == [1]


def test_digital_pdf_text(ctx, workspace):
    digital_pdf(workspace / "d.pdf", ["Hello page one", "Second page text"])
    r = run(ctx, "pdf_extract_text", path="d.pdf")
    assert r.ok and r.data["ocr_pages"] == [] and "Second page text" in r.data["text"]
    r = run(ctx, "pdf_extract_text", path="d.pdf", pages="2")
    assert "Hello" not in r.data["text"]


def test_scanned_pdf_is_ocrd(ctx, workspace):
    img = text_image(workspace / "scan.png", ["INVOICE 4471", "TOTAL DUE 1250.75"])
    scanned_pdf(workspace / "scanned.pdf", img)
    from tools import pdfkit

    with pdfkit.open_pdf(workspace / "scanned.pdf") as d:
        assert pdfkit.page_text(d[0]).strip() == ""  # really image-only
        assert pdfkit.image_objects(d[0]) == 1 and pdfkit.looks_scanned(d[0], 25)
    progress = []
    ctx.progress_cb = lambda m, p: progress.append(m)
    r = run(ctx, "pdf_extract_text", path="scanned.pdf")
    assert r.ok, r.summary
    assert r.data["ocr_pages"] == [1]
    text = r.data["text"].upper()
    assert "INVOICE" in text and "4471" in text and "1250.75" in text
    assert progress and "OCR page 1" in progress[0]
    assert r.preview["source"] == "ocr"


def test_image_ocr(ctx, workspace):
    text_image(workspace / "receipt.jpg", ["Receipt No 88213", "Amount 42.50"])
    r = run(ctx, "pdf_extract_text", path="receipt.jpg")
    assert r.ok and "88213" in r.data["text"] and "42.50" in r.data["text"]


def test_multipage_tiff(ctx, workspace):
    from PIL import Image

    a = text_image(workspace / "p1.png", ["FIRST PAGE 111"])
    b = text_image(workspace / "p2.png", ["SECOND PAGE 222"])
    ims = [Image.open(a), Image.open(b)]
    ims[0].save(workspace / "multi.tiff", save_all=True, append_images=ims[1:])
    r = run(ctx, "pdf_extract_text", path="multi.tiff")
    assert r.data["total_pages"] == 2 and "111" in r.data["text"] and "222" in r.data["text"]


def test_report_tables_merge_split(ctx, workspace):
    md = "# Summary\n\nTotals by vendor:\n\n| Vendor | Total |\n|---|---|\n| Acme | 1,250.75 |\n| Beta | 99.00 |\n\n- point one\n- point two"
    blocks = markdown_to_blocks(md)
    assert [b["type"] for b in blocks] == ["heading", "paragraph", "table", "bullets"]
    r = run(ctx, "pdf_create_report", output_path="report.pdf", title="Invoice totals", content=md)
    assert r.ok and r.outputs and r.preview["thumbnails"]
    r = run(ctx, "pdf_extract_tables", path="report.pdf")
    assert r.ok and r.data["tables"], r.summary
    t = r.data["tables"][0]
    assert t["columns"] == ["Vendor", "Total"] and ["Acme", "1,250.75"] in t["rows"]
    text_image(workspace / "img.png", ["IMAGE PAGE"])
    r = run(ctx, "pdf_merge", paths=["report.pdf", "img.png"], output_path="merged.pdf")
    assert r.ok
    from tools import pdfkit

    assert pdfkit.page_count(workspace / "merged.pdf") == 2
    r = run(ctx, "pdf_split", path="merged.pdf", ranges=["1", "2-"])
    assert r.ok and len(r.outputs) == 2
    assert (workspace / "merged_p1.pdf").exists() and (workspace / "merged_p2-.pdf").exists()


def test_report_rejects_non_pdf(ctx):
    r = run(ctx, "pdf_create_report", output_path="x.docx", title="t", content="hi")
    assert not r.ok
