"""v2.1: sandboxed code runner, process isolation, richer documents (SPEC §32)."""
import json
import sys
import zipfile

import docx
import pytest
from openpyxl import Workbook, load_workbook
from pptx import Presentation

from agent.graph import schema_tokens, select_tools
from core.errors import ValidationFailed
from security import isolation
from tools.base import REGISTRY, classify_call, execute_call, load_all_tools

load_all_tools()

ANALYSIS = """
df = pd.read_csv(INPUTS[0])
print("total", df.sales.sum())
df.plot.bar(x="region", y="sales")
plt.savefig("sales.png")
df.describe().to_csv("stats.csv")
"""


@pytest.fixture
def sales(workspace):
    p = workspace / "sales.csv"
    p.write_text("region,sales\nNorth,10\nSouth,20\nEast,15\n", "utf-8")
    return p


# ---------------------------------------------------------------------------
# run_python
# ---------------------------------------------------------------------------
def test_run_python_writes_outputs_to_a_new_folder_and_undo_removes_them(ctx, workspace, sales):
    args = {"code": ANALYSIS, "inputs": ["sales.csv"]}
    c = classify_call(ctx, "c", "run_python", args)
    assert (c.tier, c.risk) == (2, "create")
    r = execute_call(ctx, "run_python", args)
    assert r.ok, (r.summary, r.data)
    assert "total 45" in r.data["stdout"]
    out = workspace / next(p.name for p in workspace.iterdir() if p.name.startswith("Python output"))
    assert sorted(p.name for p in out.iterdir()) == ["sales.png", "stats.csv"]
    assert sorted(r.outputs) == sorted(str(p) for p in out.iterdir())
    assert (out / "sales.png").read_bytes()[:4] == b"\x89PNG"
    assert r.preview["kind"] == "code" and "pd.read_csv" in r.preview["code"]
    assert r.preview["image"].startswith("data:image/png;base64,") and r.preview["image_name"] == "sales.png"
    assert r.data["isolation"]["guards"] is True
    if sys.platform != "win32":
        assert r.data["isolation"]["rlimits"] is True
    # the code is saved with the operation (audit log / history)
    op = ctx.backup.db.one("SELECT * FROM operations WHERE op_id=?", (r.op_id,))
    assert "pd.read_csv" in json.loads(op["args_json"])["code"] and op["tool"] == "run_python"
    ctx.backup.undo(r.op_id)
    assert not out.exists()


def test_run_python_is_sandboxed(ctx, workspace, sales, tmp_path):
    secret = tmp_path / "outside.txt"
    secret.write_text("secret", "utf-8")
    code = f"""
import socket, subprocess
for name, fn in [("net", lambda: socket.create_connection(("127.0.0.1", 9), 1)),
                 ("dns", lambda: socket.getaddrinfo("example.com", 80)),
                 ("read", lambda: open({str(secret)!r}).read()),
                 ("write", lambda: open({str(tmp_path / 'evil.txt')!r}, "w")),
                 ("proc", lambda: subprocess.run(["echo", "hi"])),
                 ("ctypes", lambda: __import__("ctypes").CDLL(None))]:
    try:
        fn(); print(name, "ALLOWED")
    except Exception as e:
        print(name, "blocked")
print(open(INPUTS[0]).read().count("North"))
"""
    r = execute_call(ctx, "run_python", {"code": code, "inputs": ["sales.csv"]})
    assert r.ok, r.data
    lines = r.data["stdout"].split()
    assert "ALLOWED" not in lines, r.data["stdout"]
    assert lines.count("blocked") == 6 and lines[-1] == "1"
    assert not (tmp_path / "evil.txt").exists()


def test_run_python_errors_limits_and_setting(ctx, workspace):
    r = execute_call(ctx, "run_python", {"code": "1/0"})
    assert not r.ok and "ZeroDivisionError" in r.summary and "ZeroDivisionError" in r.data["error"]
    assert not any(p.name.startswith("Python output") for p in workspace.iterdir()), "empty folder removed"
    ctx.settings.update({"code_runner": {"timeout_seconds": 5, "memory_mb": 512}})
    r = execute_call(ctx, "run_python", {"code": "while True:\n    pass"})
    assert not r.ok and ("CPU" in r.summary or "longer than" in r.summary), r.summary
    r = execute_call(ctx, "run_python", {"code": "x = bytearray(3 * 1024 ** 3)"})
    assert not r.ok and "memory" in r.summary.lower(), r.summary
    ctx.settings.update({"code_runner": {"enabled": False}})
    r = execute_call(ctx, "run_python", {"code": "print(1)"})
    assert not r.ok and "turned off" in r.summary
    with pytest.raises(ValidationFailed):
        ctx.settings.update({"code_runner": {"timeout_seconds": 1}})
    with pytest.raises(ValidationFailed):
        ctx.settings.update({"code_runner": {"memory_mb": "lots"}})


def test_run_python_existing_folder_is_tier3_and_undo_restores(ctx, workspace):
    folder = workspace / "results"
    folder.mkdir()
    (folder / "keep.txt").write_text("old", "utf-8")
    (folder / "same.txt").write_text("same", "utf-8")
    args = {"code": "open('keep.txt','w').write('new'); open('new.txt','w').write('x')", "output_folder": "results"}
    c = classify_call(ctx, "c", "run_python", args)
    assert (c.tier, c.risk) == (3, "overwrite")
    assert classify_call(ctx, "c", "run_python", {"code": "1", "output_folder": "fresh"}).tier == 2
    r = execute_call(ctx, "run_python", args)
    assert r.ok, r.data
    assert sorted(r.data["files"]) == ["keep.txt", "new.txt"], "unchanged files are not listed"
    rows = ctx.backup.db.query("SELECT path, action FROM op_files WHERE op_id=?", (r.op_id,))
    assert {(p.split("/")[-1], a) for p, a in [(x["path"].replace("\\", "/"), x["action"]) for x in rows]} == \
        {("keep.txt", "modified"), ("new.txt", "created")}
    ctx.backup.undo(r.op_id)
    assert (folder / "keep.txt").read_text("utf-8") == "old" and not (folder / "new.txt").exists()
    assert (folder / "same.txt").exists()


def test_run_python_outside_workspace_refused(ctx, tmp_path):
    c = classify_call(ctx, "c", "run_python", {"code": "1", "output_folder": str(tmp_path / "elsewhere")})
    assert c.error
    r = execute_call(ctx, "run_python", {"code": "1", "inputs": [str(tmp_path / "x.csv")]})
    assert not r.ok


# ---------------------------------------------------------------------------
# isolation helpers
# ---------------------------------------------------------------------------
def test_isolation_helpers_off_windows(tmp_path):
    env = isolation.clean_env(tmp_path)
    assert env["COWORK_SANDBOXED"] == "1" and env["HTTPS_PROXY"].startswith("http://127.0.0.1")
    assert "COWORK_DATA_DIR" not in env and env["MPLBACKEND"] == "Agg"
    if sys.platform != "win32":
        assert isolation.create_job(memory_mb=100) is None and isolation.contain_pid(1) is None
        assert isolation.label_low(tmp_path) is False and isolation.lower_own_integrity() is False


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects")
def test_windows_job_object_and_low_integrity(ctx, workspace):
    job = isolation.create_job(memory_mb=256, cpu_seconds=5, one_process=True)
    assert job is not None
    job.close()
    code = ("import subprocess\ntry:\n    subprocess.run(['cmd', '/c', 'echo'])\nexcept Exception as e:\n"
            "    print('proc blocked')\n")
    r = execute_call(ctx, "run_python", {"code": code})
    assert r.ok and "proc blocked" in r.data["stdout"]
    assert r.data["isolation"]["job_object"] is True


def test_mcp_servers_report_isolation():
    from tools.mcp_client import ServerConfig, ServerState

    st = ServerState(ServerConfig(id="x", command="python"))
    assert st.public()["isolated"] is False and st.jobs == []


# ---------------------------------------------------------------------------
# Excel: pivot with live formulas, native charts
# ---------------------------------------------------------------------------
def _sales_book(path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Sales Data"
    ws.append(["Region", "Quarter", "Amount"])
    for row in [["North", "Q1", 100], ["South", "Q1", 50], ["North", "Q2", 70], ["East", "Q2", 30],
                ["South", "Q2", 25]]:
        ws.append(row)
    wb.save(path)
    return path


def test_excel_pivot_live_formulas_totals_and_chart(ctx, workspace):
    p = _sales_book(workspace / "sales.xlsx")
    args = {"path": "sales.xlsx", "rows": "region", "values": "Amount", "columns": "Quarter", "chart": "column"}
    assert classify_call(ctx, "c", "excel_pivot", args).tier == 2
    r = execute_call(ctx, "excel_pivot", args)
    assert r.ok, r.summary
    assert r.data["columns"] == ["Region", "Q1", "Q2"]
    assert r.data["rows"][0][0] == "East" or ["North", 100.0, 70.0] in [list(x) for x in r.data["rows"]]
    wb = load_workbook(p)
    ws = wb["Summary"]
    assert [c.value for c in ws[1]] == ["Region", "Q1", "Q2", "Total"]
    assert ws["A2"].value == "North"
    assert ws["B2"].value == "=SUMIFS('Sales Data'!$C$2:$C$6,'Sales Data'!$A$2:$A$6,$A2,'Sales Data'!$B$2:$B$6,B$1)"
    assert ws["D2"].value == "=SUM(B2:C2)" and ws["A5"].value == "Total" and ws["B5"].value == "=SUM(B2:B4)"
    assert len(ws._charts) == 1 and wb["Sales Data"]["A2"].value == "North"
    # same sheet again → Tier 3 overwrite; undo restores the original workbook
    assert classify_call(ctx, "c", "excel_pivot", args).tier == 3
    r2 = execute_call(ctx, "excel_pivot", {"path": "sales.xlsx", "rows": "Region", "values": "Amount",
                                           "agg": "average", "output_sheet": "Avg"})
    assert r2.ok and load_workbook(p)["Avg"]["B2"].value.startswith("=IFERROR(AVERAGEIFS(")
    ctx.backup.undo(r2.op_id)
    ctx.backup.undo(r.op_id)
    assert load_workbook(p).sheetnames == ["Sales Data"]
    bad = execute_call(ctx, "excel_pivot", {"path": "sales.xlsx", "rows": "Nope", "values": "Amount"})
    assert not bad.ok and "Region" in bad.summary


def test_excel_add_chart_native_and_validated(ctx, workspace):
    p = _sales_book(workspace / "sales.xlsx")
    for kind in ("column", "bar", "line", "pie", "scatter"):
        r = execute_call(ctx, "excel_add_chart", {"path": "sales.xlsx", "data_range": "A1:C6", "chart_type": kind,
                                                  "title": f"{kind} chart"})
        assert r.ok, r.summary
    wb = load_workbook(p)
    assert len(wb["Sales Data"]._charts) == 5
    with zipfile.ZipFile(p) as z:
        assert sum(n.startswith("xl/charts/chart") for n in z.namelist()) == 5
    assert not execute_call(ctx, "excel_add_chart", {"path": "sales.xlsx", "data_range": "A1"}).ok
    assert not execute_call(ctx, "excel_add_chart", {"path": "sales.xlsx", "data_range": "A1:A6"}).ok


# ---------------------------------------------------------------------------
# Word review mode
# ---------------------------------------------------------------------------
def _contract(path):
    d = docx.Document()
    p = d.add_paragraph("The term of this Agreement is ")
    p.add_run("twelve (12) months").bold = True
    p.add_run(" from the Effective Date.")
    d.add_paragraph("Either party may terminate with 30 days notice.")
    d.add_table(rows=1, cols=1).cell(0, 0).text = "Fees are payable within 60 days."
    d.save(str(path))
    return path


def test_word_review_tracked_changes_and_comments(ctx, workspace):
    _contract(workspace / "contract.docx")
    args = {"path": "contract.docx", "changes": [
        {"find": "twelve (12) months", "replace": "twenty-four (24) months", "comment": "Longer term per policy"},
        {"find": "30 days", "replace": "60 days"},
        {"find": "within 60 days", "comment": "Check against the payment policy"},
        {"find": " from the Effective Date", "replace": ""},
        {"find": "not in the document", "replace": "x"}]}
    c = classify_call(ctx, "c", "word_review", args)
    assert (c.tier, c.risk) == (2, "create")
    r = execute_call(ctx, "word_review", args)
    assert r.ok, r.summary
    out = workspace / "contract (reviewed).docx"
    assert r.outputs == [str(out)] and "3 tracked change(s), 2 comment(s); 1 not found" in r.summary
    xml = zipfile.ZipFile(out).read("word/document.xml").decode()
    assert xml.count("<w:del ") == 3 and xml.count("<w:ins ") == 2 and 'w:author="Star Desk"' in xml
    assert "<w:delText>twelve (12) months</w:delText>" in xml.replace(' xml:space="preserve"', "")
    assert xml.count("<w:commentRangeStart") == 2 and xml.count("<w:commentReference") == 2
    d = docx.Document(str(out))
    assert [c.text for c in d.comments] == ["Longer term per policy", "Check against the payment policy"]
    ins_run = next(r for r in d.element.body.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}ins"))
    assert ins_run.find(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}b") is not None, \
        "the replacement keeps the original formatting"
    # the original is untouched; reviewing again overwrites the copy → Tier 3
    assert "<w:del " not in zipfile.ZipFile(workspace / "contract.docx").read("word/document.xml").decode()
    assert classify_call(ctx, "c", "word_review", args).tier == 3
    none = execute_call(ctx, "word_review", {"path": "contract.docx", "changes": [{"find": "zzz", "comment": "x"}]})
    assert not none.ok and "text not found" in none.summary
    ctx.backup.undo(r.op_id)
    assert not out.exists()


# ---------------------------------------------------------------------------
# PowerPoint charts
# ---------------------------------------------------------------------------
def test_ppt_create_with_native_charts(ctx, workspace):
    r = execute_call(ctx, "ppt_create", {"output_path": "deck.pptx", "title": "Q2 review", "slides": [
        {"title": "Revenue by region", "chart": {"type": "column", "categories": ["North", "South", "East"],
                                                 "series": [{"name": "Revenue", "values": [170, 75, 30]}]},
         "notes": "North leads"},
        {"title": "Mix", "chart": {"type": "pie", "categories": ["A", "B"], "series": [{"name": "Share",
                                                                                         "values": [60, 40]}]},
         "bullets": ["A is up"]},
        {"title": "Trend", "chart": {"type": "line", "categories": ["Q1", "Q2"],
                                     "series": [{"name": "N", "values": [1, 2]}, {"name": "S", "values": [2]}]}}]})
    assert r.ok, r.summary
    prs = Presentation(str(workspace / "deck.pptx"))
    charts = [sh.chart for s in prs.slides for sh in s.shapes if sh.has_chart]
    assert len(charts) == 3 and len(prs.slides) == 5  # title + 3 chart slides + the bullets slide of "Mix"
    assert list(charts[0].plots[0].categories) == ["North", "South", "East"]
    assert charts[2].has_legend and len(list(charts[2].plots[0].series)) == 2


# ---------------------------------------------------------------------------
# tool selection stays inside the budget
# ---------------------------------------------------------------------------
def test_new_tools_are_filtered_and_within_budget():
    for name, group in [("run_python", "code"), ("excel_pivot", "excel_charts"), ("excel_add_chart", "excel_charts"),
                        ("word_review", "word_review")]:
        assert REGISTRY[name].group == group
    cases = {"Run a regression on data.csv and plot it": {"code", "excel"},
             "Make a pivot of sales by region in sales.xlsx with a chart": {"excel", "excel_charts"},
             "Review this contract and redline the payment terms": {"word", "word_review"}}
    for text, want in cases.items():
        sel = select_tools(text)
        assert want <= sel.groups, (text, sel.groups)
        assert sel.est_tokens <= 3600
    hi = select_tools("hi, can you help me tidy things up?")
    assert not {"code", "excel_charts", "word_review"} & hi.groups
    assert schema_tokens([REGISTRY["run_python"]]) < 250
