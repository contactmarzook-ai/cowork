"""v1.6: batch folder processor, offline RAG + semantic_search, Brand Kit (SPEC §21)."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from tests.conftest import make_xlsx
from tests.test_outlook import fake_outlook  # noqa: F401  (fixture)
from tools.base import classify_call, execute_call


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
class FakeLLM:
    """Answers each batch call from a function of the prompt; records the calls."""

    def __init__(self, fn):
        self.fn, self.calls = fn, []

    def invoke(self, msgs):
        from langchain_core.messages import AIMessage

        self.calls.append(msgs)
        return AIMessage(content=self.fn(msgs))


def _file_of(msgs) -> str:
    human = msgs[1].content
    return human.split("File: ", 1)[1].split("\n", 1)[0]


def _invoices(ctx, workspace, n=4):
    d = workspace / "Invoices"
    d.mkdir()
    for i in range(1, n + 1):
        execute_call(ctx, "word_create", {"output_path": str(d / f"inv_{i:02d}.docx"), "title": f"Invoice INV-{i:03d}",
                                          "content": f"Vendor: Acme {i}\n\nTotal due: {i * 100}.50"})
    return d


def _batch_args(d: Path, out: Path, **kw):
    return {"folder_path": str(d), "glob_pattern": "*.docx", "instruction": "Get the invoice number and total",
            "output_schema": ["Invoice no", "Total"], "output_path": str(out), **kw}


def _rows(xlsx: Path) -> list[list]:
    import openpyxl

    wb = openpyxl.load_workbook(xlsx)
    return [list(r) for r in wb.active.iter_rows(values_only=True)]


# ---------------------------------------------------------------------------
# 1. batch_process_folder
# ---------------------------------------------------------------------------
def test_batch_happy_path_rows_progress_and_format(ctx, workspace):
    d = _invoices(ctx, workspace)
    out = workspace / "summary.xlsx"

    def answer(msgs):
        text = msgs[1].content
        num = text.split("Invoice INV-")[1][:3]
        total = text.split("Total due: ")[1].split()[0]
        return f'```json\n{{"invoice no": "INV-{num}", "TOTAL": {total}}}\n```'

    llm = FakeLLM(answer)
    ctx.extras["llm"] = lambda: llm
    progress = []
    ctx.progress_cb = lambda m, p: progress.append((m, p))
    assert classify_call(ctx, "c", "batch_process_folder", _batch_args(d, out)).tier == 2
    r = execute_call(ctx, "batch_process_folder", _batch_args(d, out))
    assert r.ok, r.summary
    assert "Processed 4 file(s)" in r.summary and "4 OK" in r.summary
    rows = _rows(out)
    assert rows[0] == ["File", "Invoice no", "Total", "Status / Error"]
    assert rows[1] == ["inv_01.docx", "INV-001", 100.5, "OK"] and rows[4][1] == "INV-004"
    assert len(llm.calls) == 4  # one compact call per file
    assert all('Keys (exactly): ["Invoice no", "Total"]' in c[0].content for c in llm.calls)
    assert [m for m, _ in progress][:2] == ["Processing file 1/4: inv_01.docx", "Processing file 2/4: inv_02.docx"]
    import openpyxl

    ws = openpyxl.load_workbook(out).active
    assert ws.freeze_panes == "A2" and ws.auto_filter.ref and ws["A1"].font.bold
    assert r.preview["kind"] == "table" and r.preview["total_rows"] == 4
    # undo removes the new table
    ctx.backup.undo(r.op_id)
    assert not out.exists()


def test_batch_records_per_file_errors_and_continues(ctx, workspace):
    d = _invoices(ctx, workspace, 3)
    (d / "broken.docx").write_bytes(b"not a real docx")
    out = workspace / "out.xlsx"

    def answer(msgs):
        f = _file_of(msgs)
        if f == "inv_02.docx":
            return "Sorry, I cannot help with that."  # no JSON, even after the strict retry
        return '{"Invoice no": "X", "Total": 1}'

    llm = FakeLLM(answer)
    ctx.extras["llm"] = lambda: llm
    r = execute_call(ctx, "batch_process_folder", _batch_args(d, out))
    assert r.ok and "2 OK" in r.summary and "2 with errors" in r.summary
    status = {row[0]: row[3] for row in _rows(out)[1:]}
    assert status["inv_01.docx"] == "OK" and status["inv_03.docx"] == "OK"
    assert status["broken.docx"].startswith("Error:")
    assert status["inv_02.docx"].startswith("Error:") and "JSON" in status["inv_02.docx"]
    assert sum(1 for c in llm.calls if _file_of(c) == "inv_02.docx") == 2  # retried once with a strict prompt


def test_batch_cancel_mid_way_saves_partial_rows(ctx, workspace):
    d = _invoices(ctx, workspace, 5)
    out = workspace / "partial.xlsx"
    ctx.cancel = threading.Event()

    def answer(msgs):
        if _file_of(msgs) == "inv_02.docx":
            ctx.cancel.set()  # the user presses Stop while file 2 is being processed
        return '{"Invoice no": "N", "Total": 2}'

    ctx.extras["llm"] = lambda: FakeLLM(answer)
    r = execute_call(ctx, "batch_process_folder", _batch_args(d, out))
    assert not r.ok and "Cancelled after 2 of 5 files" in r.summary
    status = [row[3] for row in _rows(out)[1:]]
    assert status == ["OK", "OK", "Cancelled", "Cancelled", "Cancelled"]


def test_batch_overwrite_is_tier3_csv_and_max_files(ctx, workspace):
    d = _invoices(ctx, workspace, 4)
    out = workspace / "res.csv"
    out.write_text("old", encoding="utf-8")
    ctx.extras["llm"] = lambda: FakeLLM(lambda m: '{"result": {"Invoice no": "A", "Total": "9"}}')
    c = classify_call(ctx, "c", "batch_process_folder", _batch_args(d, out, max_files=2))
    assert (c.tier, c.risk) == (3, "overwrite")
    r = execute_call(ctx, "batch_process_folder", _batch_args(d, out, max_files=2))
    assert r.ok and "2 more file(s) skipped" in r.summary
    text = out.read_text(encoding="utf-8-sig").splitlines()
    assert text[0] == "File,Invoice no,Total,Status / Error" and text[1] == "inv_01.docx,A,9,OK" and len(text) == 3
    ctx.backup.undo(r.op_id)
    assert out.read_text(encoding="utf-8") == "old"


def test_batch_needs_matches_and_model(ctx, workspace):
    (workspace / "empty").mkdir()
    ctx.extras["llm"] = lambda: FakeLLM(lambda m: "{}")
    r = execute_call(ctx, "batch_process_folder", _batch_args(workspace / "empty", workspace / "o.xlsx"))
    assert not r.ok and "No files match" in r.summary
    ctx.extras.pop("llm")
    r = execute_call(ctx, "batch_process_folder", _batch_args(workspace / "empty", workspace / "o.xlsx"))
    assert not r.ok and "AI model" in r.summary
    r = execute_call(ctx, "batch_process_folder", _batch_args(workspace, workspace / "o.txt"))
    assert not r.ok and ".xlsx or .csv" in r.summary


def test_batch_parse_row_is_lenient():
    from tools.batch import parse_row

    cols = ["Invoice no", "Total", "Items"]
    assert parse_row('<think>hmm</think> Here: {"invoice_no": "7", "total": 3.5, "items": ["a", "b"]} done', cols) == \
        {"Invoice no": "7", "Total": 3.5, "Items": "a, b"}
    assert parse_row('{"Invoice no": null}', cols) == {"Invoice no": "", "Total": "", "Items": ""}
    with pytest.raises(ValueError):
        parse_row("no json here", cols)


def test_mock_model_answers_batch_prompts(ctx, workspace):
    from llm.mock import MockChatModel

    d = _invoices(ctx, workspace, 2)
    ctx.extras["llm"] = lambda: MockChatModel()
    r = execute_call(ctx, "batch_process_folder", _batch_args(d, workspace / "m.xlsx"))
    assert r.ok and _rows(workspace / "m.xlsx")[1][1:] == ["(mock mode)", "(mock mode)", "OK"]


# ---------------------------------------------------------------------------
# 2. RAG
# ---------------------------------------------------------------------------
def _corpus(ctx, ws: Path):
    execute_call(ctx, "word_create", {"output_path": str(ws / "contract_acme.docx"), "title": "Supply agreement",
                                      "content": "Either party may terminate this agreement with ninety days "
                                                 "written notice.\n\nPayment terms are net 30."})
    execute_call(ctx, "ppt_create", {"output_path": str(ws / "q3_review.pptx"), "title": "Q3 review",
                                     "slides": [{"title": "Revenue", "bullets": ["Revenue grew 12 percent"]},
                                                {"title": "Hiring", "bullets": ["We hired four engineers"]}]})
    execute_call(ctx, "pdf_create_report", {"output_path": str(ws / "policy.pdf"), "title": "Travel policy",
                                            "content": "Employees book economy class flights. Hotel limit is "
                                                       "150 per night."})
    make_xlsx(ws / "budget.xlsx", [["Department", "Budget"], ["Marketing", 5000], ["Engineering", 9000]],
              sheet="FY26")
    (ws / "notes.md").write_text("# Notes\nThe office wifi password rotates monthly.\n", encoding="utf-8")
    (ws / "sub").mkdir()
    (ws / "sub" / "minutes.txt").write_text("Board meeting minutes: dividend approved.", encoding="utf-8")
    (ws / ".hidden").mkdir()
    (ws / ".hidden" / "secret.txt").write_text("terminate hidden", encoding="utf-8")


@pytest.fixture
def rag(container, ctx, workspace):
    from core import rag as rag_mod

    _corpus(ctx, workspace)
    ix = container.rag
    ws_id = container.settings.workspaces()[0]["id"]
    rag_mod.set_index(ix)
    yield ix, ws_id
    ix.stop()
    rag_mod.set_index(None)


def test_rag_indexes_every_type_and_search_cites_sources(rag, ctx, workspace):
    ix, ws_id = rag
    ix.settings.update({"rag": {"workspaces": [ws_id]}})
    st = ix.index_workspace(ws_id)
    assert st.state == "done" and st.files_total == 6 and st.changed == 6 and not st.failed
    files = {Path(r["path"]).name: r for r in ix.db.query("SELECT * FROM rag_files")}
    assert set(files) == {"contract_acme.docx", "q3_review.pptx", "policy.pdf", "budget.xlsx", "notes.md",
                          "minutes.txt"}  # hidden folders skipped
    refs = {r["ref"] for r in ix.db.query("SELECT ref FROM rag_chunks")}
    assert {"page 1", "slide 2", "sheet FY26"} <= refs
    ctx.settings = ix.settings
    r = execute_call(ctx, "semantic_search", {"query": "how much notice to terminate the agreement", "top_k": 3})
    assert r.ok, r.summary
    top = r.data["results"][0]
    assert top["file"] == "contract_acme.docx" and "ninety days" in top["snippet"] and top["ref"].startswith("para")
    assert set(top) >= {"path", "ref", "snippet", "score"}
    r = execute_call(ctx, "semantic_search", {"query": "engineers hired"})
    assert r.data["results"][0]["file"] == "q3_review.pptx" and r.data["results"][0]["ref"] == "slide 3"
    r = execute_call(ctx, "semantic_search", {"query": "hotel limit per night"})
    assert r.data["results"][0]["file"] == "policy.pdf" and r.data["results"][0]["ref"] == "page 1"
    r = execute_call(ctx, "semantic_search", {"query": "marketing budget", "top_k": 1})
    assert r.data["results"][0]["ref"] == "sheet FY26"
    # folder filter
    r = execute_call(ctx, "semantic_search", {"query": "dividend approved", "folder": str(workspace / "sub")})
    assert [x["file"] for x in r.data["results"]] == ["minutes.txt"]


def test_rag_incremental_reindex_only_changed_and_drops_deleted(rag, workspace):
    ix, ws_id = rag
    ix.settings.update({"rag": {"workspaces": [ws_id]}})
    ix.index_workspace(ws_id)
    before = {r["path"]: r["indexed_at"] for r in ix.db.query("SELECT path, indexed_at FROM rag_files")}
    st = ix.index_workspace(ws_id)
    assert st.changed == 0 and st.removed == 0  # nothing changed → nothing re-read
    time.sleep(0.01)
    (workspace / "notes.md").write_text("# Notes\nParking moved to level B2.\n", encoding="utf-8")
    os.utime(workspace / "notes.md", (time.time() + 5, time.time() + 5))
    (workspace / "sub" / "minutes.txt").unlink()
    (workspace / "new.txt").write_text("Quarterly fire drill on Friday.", encoding="utf-8")
    st = ix.index_workspace(ws_id)
    assert st.changed == 2 and st.removed == 1
    after = {r["path"] for r in ix.db.query("SELECT path FROM rag_files")}
    assert str(workspace / "new.txt") in after and str(workspace / "sub" / "minutes.txt") not in after
    assert not ix.db.query("SELECT 1 FROM rag_chunks WHERE text LIKE '%dividend%'")
    assert ix.search("parking level", 1)[0]["file"] == "notes.md"
    assert set(before) - after == {str(workspace / "sub" / "minutes.txt")}
    # an embedder change re-indexes everything
    ix.db.execute("UPDATE rag_files SET embedder='old-model'")
    assert ix.index_workspace(ws_id).changed == len(after)


def test_semantic_search_only_returns_approved_paths(rag, ctx, workspace, tmp_path):
    ix, ws_id = rag
    ix.settings.update({"rag": {"workspaces": [ws_id]}})
    ix.index_workspace(ws_id)
    from security.sandbox import Sandbox

    ctx.sandbox = Sandbox([str(tmp_path / "elsewhere")])  # the folder was removed from the approved list
    (tmp_path / "elsewhere").mkdir()
    r = execute_call(ctx, "semantic_search", {"query": "terminate agreement"})
    assert r.ok and r.data["results"] == []


def test_semantic_search_without_index_explains(ctx):
    from core import rag as rag_mod

    rag_mod.set_index(None)
    r = execute_call(ctx, "semantic_search", {"query": "anything"})
    assert not r.ok and "Index workspace" in r.summary


def test_rag_api_background_index_status_and_remove(rag, client):
    ix, ws_id = rag
    st = client.post(f"/api/rag/workspaces/{ws_id}/index").json()
    assert st["workspaces"][ws_id]["enabled"]
    assert ix.wait_idle(30)
    st = client.get("/api/rag/status").json()
    w = st["workspaces"][ws_id]
    assert w["state"] == "done" and w["files"] == 6 and w["chunks"] >= 6 and st["embedder"] == "hash-v1"
    assert client.post("/api/rag/workspaces/nope/index").status_code == 404
    st = client.delete(f"/api/rag/workspaces/{ws_id}").json()
    assert not st["workspaces"][ws_id]["enabled"] and st["workspaces"][ws_id]["files"] == 0
    assert ix.db.one("SELECT COUNT(*) AS n FROM rag_chunks")["n"] == 0


def test_embedder_falls_back_offline_and_hash_is_stable(tmp_path):
    from core.rag import HashEmbedder, make_embedder

    e = make_embedder("auto", dirs=(tmp_path / "user", tmp_path / "bundled"))  # no model files anywhere
    assert e.name == "hash-v1"
    a, b = HashEmbedder().embed(["Invoices from March"]), HashEmbedder().embed(["Invoices from March"])
    assert (a == b).all() and abs(float((a[0] ** 2).sum()) - 1) < 1e-5
    q = HashEmbedder().embed_query("invoice")
    assert float(q @ HashEmbedder().embed_query("invoices")) > 0.5


def test_tool_routing_offers_batch_and_search():
    from agent.graph import select_tools
    from tools.base import load_all_tools

    specs = list(load_all_tools().values())
    assert "batch" in select_tools("Extract the total from every PDF in Invoices", specs=specs).groups
    assert "rag" in select_tools("Which contracts mention a termination clause?", specs=specs).groups
    assert not {"batch", "rag"} & select_tools("clean budget.xlsx", specs=specs).groups


# ---------------------------------------------------------------------------
# 3. Brand Kit
# ---------------------------------------------------------------------------
@pytest.fixture
def brand_files(ctx, tmp_path):
    from PIL import Image

    kit = tmp_path / "brandkit"
    kit.mkdir()
    import docx

    d = docx.Document()
    d.sections[0].header.paragraphs[0].text = "ACME LETTERHEAD"
    d.save(kit / "letterhead.docx")
    from pptx import Presentation

    prs = Presentation()
    prs.slide_width = 9144000  # 4:3-ish custom size marks "our" master
    prs.save(kit / "master.pptx")
    Image.new("RGB", (400, 120), (200, 30, 30)).save(kit / "logo.png")
    return kit


def test_brand_api_validates_and_reports(client, brand_files):
    r = client.put("/api/brand", json={"word_template_path": str(brand_files / "logo.png")})
    assert r.status_code == 422 and "Word" in r.json()["error"]["message"]
    r = client.put("/api/brand", json={"logo_path": str(brand_files / "nope.png")})
    assert r.status_code == 422 and "not found" in r.json()["error"]["message"]
    r = client.put("/api/brand", json={"word_template_path": str(brand_files / "letterhead.docx"),
                                       "logo_path": str(brand_files / "logo.png"),
                                       "email_signature": "Priya\nFinance team"}).json()
    assert r["exists"] == {"word_template_path": True, "ppt_template_path": False, "logo_path": True}
    assert r["email_signature"] == "Priya\nFinance team"
    r = client.put("/api/brand", json={"logo_path": ""}).json()
    assert r["logo_path"] is None and r["word_template_path"]


def test_brand_word_and_ppt_fallback_override_and_opt_out(ctx, workspace, brand_files):
    import docx
    from pptx import Presentation

    other = workspace / "other.docx"
    docx.Document().save(other)
    ctx.settings.update({"brand": {"word_template_path": str(brand_files / "letterhead.docx"),
                                   "ppt_template_path": str(brand_files / "master.pptx")}})
    r = execute_call(ctx, "word_create", {"output_path": str(workspace / "memo.docx"), "title": "Memo",
                                          "content": "Hello"})
    assert r.ok and r.data["brand"] == ["letterhead"] and "letterhead" in r.summary
    assert docx.Document(workspace / "memo.docx").sections[0].header.paragraphs[0].text == "ACME LETTERHEAD"
    r = execute_call(ctx, "word_create", {"output_path": str(workspace / "memo2.docx"), "title": "Memo",
                                          "content": "Hi", "template_path": str(other)})
    assert "brand" not in r.data  # a one-off template wins
    r = execute_call(ctx, "word_create", {"output_path": str(workspace / "memo3.docx"), "title": "Memo",
                                          "content": "Hi", "use_brand_kit": False})
    assert "brand" not in r.data
    assert docx.Document(workspace / "memo3.docx").sections[0].header.paragraphs[0].text != "ACME LETTERHEAD"
    r = execute_call(ctx, "ppt_create", {"output_path": str(workspace / "deck.pptx"), "title": "Deck",
                                         "slides": [{"title": "A", "bullets": ["x"]}]})
    assert r.ok and r.data["brand"] == ["master deck"]
    assert Presentation(workspace / "deck.pptx").slide_width == 9144000


def test_brand_logo_on_pdf_and_missing_file_is_noted(ctx, workspace, brand_files):
    from tools import pdfkit

    ctx.settings.update({"brand": {"logo_path": str(brand_files / "logo.png")}})
    r = execute_call(ctx, "pdf_create_report", {"output_path": str(workspace / "r.pdf"), "title": "Report",
                                                "content": "Body"})
    assert r.ok and r.data["brand"] == ["logo"]
    import pypdfium2.raw as raw

    with pdfkit.open_pdf(workspace / "r.pdf") as d:
        page = d[0]
        imgs = list(page.get_objects(filter=(raw.FPDF_PAGEOBJ_IMAGE,)))
        assert len(imgs) == 1
        left, _bottom, _right, top = imgs[0].get_bounds()
        w, h = page.get_size()
        assert left > w / 2 and top > h - 100  # top-right (PDF y grows upwards)
    (brand_files / "logo.png").unlink()
    r = execute_call(ctx, "pdf_create_report", {"output_path": str(workspace / "r2.pdf"), "title": "Report",
                                                "content": "Body"})
    assert r.ok and "brand" not in r.data and "not found" in r.data["brand_note"]
    ctx.settings.update({"brand": {"word_template_path": str(brand_files / "gone.docx")}})
    r = execute_call(ctx, "word_create", {"output_path": str(workspace / "m.docx"), "title": "M", "content": "x"})
    assert r.ok and "not found" in r.data["brand_note"]


def test_brand_signature_on_drafts(ctx, workspace, fake_outlook):  # noqa: F811
    from core.brand import apply_signature
    from tools.base import REGISTRY, parse_args

    ctx.settings.update({"brand": {"email_signature": "Regards,\nPriya — Finance"}})
    args = {"to": ["a@b.com"], "subject": "Totals", "body": "Hi team,\n\nTotals attached."}
    spec = REGISTRY["outlook_create_draft"]
    desc = spec.describe(ctx, parse_args(spec, args))
    assert desc["preview"]["body_text"].endswith("Totals attached.\n\nRegards,\nPriya — Finance")
    r = execute_call(ctx, "outlook_create_draft", args)
    assert r.ok and r.data["brand"] == ["signature"] and "signature" in r.summary
    mail = fake_outlook.ns.items[r.data["entry_id"]]
    assert mail.Body.endswith("Regards,\nPriya — Finance")
    # already signed → not doubled; HTML bodies get HTML
    assert apply_signature("Hi\n\nRegards,\nPriya — Finance", "Regards,\nPriya — Finance").count("Priya") == 1
    html = apply_signature("<html><body><p>Hi</p></body></html>", "Regards,\nPriya & co")
    assert html == "<html><body><p>Hi</p><br><br>Regards,<br>Priya &amp; co</body></html>"
    assert apply_signature("Hi", "<b>Priya</b><br>Finance") == "Hi\n\nPriya\nFinance"
    r = execute_call(ctx, "outlook_create_draft", {**args, "use_brand_kit": False})
    assert "brand" not in r.data and fake_outlook.ns.items[r.data["entry_id"]].Body == args["body"]


def test_brand_settings_default_shape(client):
    r = client.get("/api/brand").json()
    assert r == {"word_template_path": None, "ppt_template_path": None, "logo_path": None, "email_signature": None,
                 "exists": {"word_template_path": False, "ppt_template_path": False, "logo_path": False}}
    assert json.loads(json.dumps(client.get("/api/settings").json()))["brand"]["logo_path"] is None


def test_batch_through_the_agent_streams_progress(client, workspace):
    """A chat turn calls batch_process_folder; the tool reaches the run's model via ctx.extras and the UI gets
    tool.progress events per file."""
    from llm.mock import ScriptedChatModel
    from tests.conftest import parse_sse

    d = workspace / "Inv"
    d.mkdir()
    for n in ("a", "b"):
        (d / f"{n}.txt").write_text(f"Invoice {n.upper()}-1 total 10", encoding="utf-8")
    args = {"folder_path": str(d), "glob_pattern": "*.txt", "instruction": "invoice number",
            "output_schema": ["Invoice no"], "output_path": str(workspace / "inv.xlsx")}
    llm = ScriptedChatModel(script=[[("batch_process_folder", args)], '{"Invoice no": "A-1"}',
                                    '{"Invoice no": "B-1"}', "Both invoices are in inv.xlsx."], calls=[], bound=[])
    client.container.agent.llm_override = lambda: llm
    r = client.post("/api/chat/stream", json={"message": "Get the invoice number from every file in Inv"})
    events = parse_sse(r.text)
    progress = [d["message"] for e, d in events if e == "tool.progress"]
    assert progress[:2] == ["Processing file 1/2: a.txt", "Processing file 2/2: b.txt"]
    result = next(d for e, d in events if e == "tool.result")
    assert result["ok"] and "2 OK" in result["summary"]
    assert [row[1] for row in _rows(workspace / "inv.xlsx")[1:]] == ["A-1", "B-1"]
