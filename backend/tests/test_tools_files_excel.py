import os

import pytest
from openpyxl import load_workbook

from tests.conftest import make_xlsx
from tools.base import classify_call, execute_call


def run(ctx, name, **args):
    return execute_call(ctx, name, args)


# ---- files ----------------------------------------------------------------------
def test_list_search_read(ctx, workspace):
    (workspace / "a").mkdir()
    (workspace / "a" / "invoice_1.txt").write_text("Total due: 100")
    (workspace / "b.csv").write_text("x,y\n1,2\n")
    (workspace / ".hidden").write_text("h")
    r = run(ctx, "list_dir", path=".")
    names = [i["name"] for i in r.data["items"]]
    assert r.ok and names == ["a", "b.csv"]
    r = run(ctx, "search_files", content_query="total due")
    assert r.ok and len(r.data) == 1 and r.data[0]["path"].endswith("invoice_1.txt")
    r = run(ctx, "search_files", name_glob="*.csv")
    assert len(r.data) == 1
    r = run(ctx, "read_text_file", path="a/invoice_1.txt")
    assert r.data["text"] == "Total due: 100"


def test_outside_workspace_rejected(ctx, tmp_path):
    (tmp_path / "secret.txt").write_text("s")
    r = run(ctx, "read_text_file", path=str(tmp_path / "secret.txt"))
    assert not r.ok and "Blocked" in r.summary
    r = run(ctx, "write_text_file", path="../escape.txt", content="x")
    assert not r.ok and not (tmp_path / "escape.txt").exists()


def test_write_tiers_and_undo(ctx, workspace):
    c = classify_call(ctx, "1", "write_text_file", {"path": "n.txt", "content": "a"})
    assert c.tier == 2
    r = run(ctx, "write_text_file", path="n.txt", content="first")
    assert r.ok and r.op_id
    c = classify_call(ctx, "2", "write_text_file", {"path": "n.txt", "content": "b"})
    assert (c.tier, c.risk) == (3, "overwrite")
    r2 = run(ctx, "write_text_file", path="n.txt", content="second")
    ctx.backup.undo(r2.op_id)
    assert (workspace / "n.txt").read_text() == "first"


def test_move_copy_rename_organize_delete(ctx, workspace, monkeypatch):
    import tools.files as files_mod

    monkeypatch.setattr(files_mod, "send2trash", lambda p: __import__("shutil").rmtree(p) if os.path.isdir(p) else os.remove(p))
    for n in ("r1.pdf", "r2.pdf", "s.xlsx", "pic.png"):
        (workspace / n).write_bytes(b"x")
    r = run(ctx, "organize_files", root=".", rule="by_extension", dry_run=True)
    assert r.ok and len(r.data["moves"]) == 4 and (workspace / "r1.pdf").exists()
    assert classify_call(ctx, "x", "organize_files", {"dry_run": True}).tier == 1
    r = run(ctx, "organize_files", root=".", rule="by_extension", dry_run=False)
    assert (workspace / "PDFs" / "r1.pdf").exists() and (workspace / "Excel" / "s.xlsx").exists()
    ctx.backup.undo(r.op_id)
    assert (workspace / "r1.pdf").exists() and not (workspace / "PDFs").exists()

    r = run(ctx, "copy_path", src="r1.pdf", dest="copies")  # dest folder doesn't exist -> treated as file path
    assert r.ok
    (workspace / "dir").mkdir()
    r = run(ctx, "move_path", src="r2.pdf", dest="dir")
    assert (workspace / "dir" / "r2.pdf").exists()
    r = run(ctx, "rename_path", path="dir/r2.pdf", new_name="renamed.pdf")
    assert (workspace / "dir" / "renamed.pdf").exists()
    assert classify_call(ctx, "d", "delete_path", {"path": "pic.png"}).tier == 3
    r = run(ctx, "delete_path", path="pic.png")
    assert r.ok and not (workspace / "pic.png").exists()
    ctx.backup.undo(r.op_id)
    assert (workspace / "pic.png").exists()
    r = run(ctx, "delete_path", path=str(workspace))
    assert not r.ok


def test_docx_read(ctx, workspace):
    import zipfile

    p = workspace / "memo.docx"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("word/document.xml", '<w:document><w:body><w:p><w:r><w:t>Hello &amp; welcome</w:t></w:r></w:p>'
                                        '<w:p><w:r><w:t>Line two</w:t></w:r></w:p></w:body></w:document>')
    r = run(ctx, "read_text_file", path="memo.docx")
    assert "Hello & welcome\nLine two" in r.data["text"]


# ---- excel ------------------------------------------------------------------------
@pytest.fixture
def sales(workspace):
    return make_xlsx(workspace / "sales.xlsx", [
        ["Quarterly sales report", None, None, None],
        [None, None, None, None],
        ["Region", "Rep", " Amount ", "Status"],
        ["North", "Ann", "1,200.50", "Paid"],
        ["South", "Bob", 300, "paid "],
        ["North", "Cy", 500, "Open"],
        ["North", "Ann", "1,200.50", "Paid"],
        [None, None, None, None],
    ])


def test_excel_inspect_detects_header(ctx, sales):
    r = run(ctx, "excel_inspect", path="sales.xlsx")
    sheet = r.data["sheets"][0]
    assert [c["name"] for c in sheet["columns"]] == ["Region", "Rep", "Amount", "Status"]
    assert sheet["rows"] == 4


def test_excel_transform_pipeline(ctx, sales, workspace):
    ops = [{"op": "trim"}, {"op": "dedupe"}, {"op": "fix_types", "columns": {"amount": "number"}},
           {"op": "filter", "column": "Status", "operator": "==", "value": "paid"},
           {"op": "groupby", "by": ["Region"], "agg": {"Amount": "sum"}},
           {"op": "sort", "by": "Amount", "ascending": False}]
    preview = run(ctx, "excel_transform", path="sales.xlsx", ops=ops)
    assert preview.ok and preview.data["rows"] == [["North", 1200.5], ["South", 300.0]]
    assert classify_call(ctx, "1", "excel_transform", {"path": "sales.xlsx", "ops": ops}).tier == 1

    r = run(ctx, "excel_transform", path="sales.xlsx", ops=ops, output_path="sales_summary.xlsx")
    assert r.ok and r.outputs
    wb = load_workbook(workspace / "sales_summary.xlsx")
    ws = wb["Result"]
    assert ws["A1"].value == "Region" and ws["A1"].font.bold and ws.freeze_panes == "A2"
    assert ws["B2"].value == 1200.5 and ws["B2"].number_format == "#,##0.00"

    # adding to the same file -> new sheet (tier 2), keeps existing sheets
    assert classify_call(ctx, "2", "excel_transform", {"path": "sales.xlsx", "ops": ops,
                                                       "output_path": "sales.xlsx"}).tier == 2
    r = run(ctx, "excel_transform", path="sales.xlsx", ops=ops, output_path="sales.xlsx", output_sheet="Summary")
    wb = load_workbook(workspace / "sales.xlsx")
    assert wb.sheetnames == ["Data", "Summary"]
    assert wb["Data"]["A1"].value == "Quarterly sales report"
    # replace whole file -> tier 3
    assert classify_call(ctx, "3", "excel_transform", {"path": "sales.xlsx", "output_path": "sales.xlsx",
                                                       "if_exists": "replace"}).tier == 3
    ctx.backup.undo(r.op_id)
    assert load_workbook(workspace / "sales.xlsx").sheetnames == ["Data"]


def test_excel_add_column_total_and_merge(ctx, workspace):
    make_xlsx(workspace / "a.xlsx", [["ID", "Gross", "Tax"], [1, 100, 10], [2, 50, 5]])
    make_xlsx(workspace / "b.xlsx", [["ID", "Name"], [1, "Acme"], [2, "Beta"]])
    ops = [{"op": "add_column", "name": "Net", "expr": {"op": "sub", "left": "Gross", "right": "Tax"}},
           {"op": "merge", "other_path": "b.xlsx", "on": ["ID"], "how": "left"}, {"op": "total_row"}]
    r = run(ctx, "excel_transform", path="a.xlsx", ops=ops)
    assert r.ok, r.summary
    rows = r.data["rows"]
    assert rows[0] == [1, 100, 10, 90, "Acme"]
    assert rows[-1][1] == 150 and rows[-1][3] == 135


def test_excel_bad_op_is_reported(ctx, sales):
    r = run(ctx, "excel_transform", path="sales.xlsx", ops=[{"op": "eval", "code": "import os"}])
    assert not r.ok and "Unknown op" in r.summary
    r = run(ctx, "excel_transform", path="sales.xlsx", ops=[{"op": "select", "columns": ["Nope"]}])
    assert not r.ok and "Columns" in r.summary


def test_excel_update_cells_protects_formulas(ctx, workspace):
    p = make_xlsx(workspace / "f.xlsx", [["A", "B", "Sum"], [1, 2, "=A2+B2"]])
    r = run(ctx, "excel_update_cells", path="f.xlsx", updates=[{"cell": "A2", "value": 10}, {"cell": "C2", "value": 0}])
    assert r.ok and len(r.data["skipped"]) == 1
    wb = load_workbook(p)
    assert wb.active["A2"].value == 10 and wb.active["C2"].value == "=A2+B2"
    ctx.backup.undo(r.op_id)
    assert load_workbook(p).active["A2"].value == 1


def test_excel_write_table_and_csv_merge(ctx, workspace):
    r = run(ctx, "excel_write_table", path="out.xlsx", columns=["Name", "Total"], rows=[["a", "1,000"], ["b", 2]])
    assert r.ok
    ws = load_workbook(workspace / "out.xlsx").active
    assert ws["B2"].value == 1000
    (workspace / "c1.csv").write_text("Name,Total\nx,1\n", encoding="utf-8")
    (workspace / "c2.csv").write_text("Name;Total\ny;2\n", encoding="utf-8")
    r = run(ctx, "excel_merge_files", paths=["c1.csv", "c2.csv"], output_path="merged.xlsx")
    assert r.ok and r.data["rows"] == 2 and r.data["columns"] == ["Source file", "Name", "Total"]
