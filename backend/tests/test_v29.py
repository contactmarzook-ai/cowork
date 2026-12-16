"""v2.9: copy-first file safety (SPEC §41.3), SQLite tuning, prompt order, hardware guide."""
from openpyxl import Workbook, load_workbook

from llm.mock import ScriptedChatModel
from tests.conftest import parse_sse


def script(container, *items):
    m = ScriptedChatModel(script=list(items), calls=[])
    container.agent.llm_override = lambda: m
    return m


def consume(gen):
    return parse_sse("".join(gen))


def book(path, value=1):
    wb = Workbook()
    wb.active["A1"] = value
    wb.save(path)


def cell(path):
    return load_workbook(path).active["A1"].value


def update(path="Budget.xlsx", value=99):
    return ("excel_update_cells", {"path": path, "updates": [{"cell": "A1", "value": value}]})


# ---------------- copy-first ----------------

def test_existing_excel_asks_and_defaults_to_copy(container, workspace):
    book(workspace / "Budget.xlsx")
    model = script(container, [update()], "Done.")
    agent = container.agent
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "set A1 to 99"))
    assert [e for e, _ in ev][-2:] == ["approval.required", "run.paused"], "a Tier 2 edit of an existing file asks"
    fc = ev[-2][1]["actions"][0]["file_choice"]
    assert fc["name"] == "Budget.xlsx" and fc["copy_name"] == "Budget_StarDesk_Copy.xlsx" and fc["default"] == "copy"
    ev2 = consume(agent.stream_approve(t, ev[-2][1]["approval_id"], "approve"))  # no answer = copy
    res = next(d for e, d in ev2 if e == "tool.result")
    assert res["ok"] and res["on_copy"]["banner"] == "Completed on copy — your original file is untouched."
    assert cell(workspace / "Budget.xlsx") == 1, "the original is untouched"
    assert cell(workspace / "Budget_StarDesk_Copy.xlsx") == 99
    assert "worked on a copy" in model.calls[-1][-1].content
    call = next(d for e, d in ev2 if e == "tool.call")
    assert call["args"]["path"].endswith("Budget_StarDesk_Copy.xlsx")


def test_choice_is_remembered_per_chat_and_copy_is_own_work(container, workspace):
    book(workspace / "Budget.xlsx")
    agent = container.agent
    script(container, [update(value=5)], "ok")
    t = agent.create_thread()["thread_id"]
    ap = consume(agent.stream_chat(t, "edit"))[-2][1]
    consume(agent.stream_approve(t, ap["approval_id"], "approve", file_choices={ap["actions"][0]["call_id"]: "copy"}))
    # the next edit names the original again: no card, it goes to the same copy
    script(container, [update(value=6)], "ok")
    ev = consume(agent.stream_chat(t, "edit again"))
    assert "approval.required" not in [e for e, _ in ev]
    assert cell(workspace / "Budget.xlsx") == 1 and cell(workspace / "Budget_StarDesk_Copy.xlsx") == 6
    # editing the copy itself never asks
    script(container, [update("Budget_StarDesk_Copy.xlsx", 7)], "ok")
    ev = consume(agent.stream_chat(t, "edit the copy"))
    assert "approval.required" not in [e for e, _ in ev] and cell(workspace / "Budget_StarDesk_Copy.xlsx") == 7
    # a different chat asks again
    script(container, [update(value=8)], "ok")
    t2 = agent.create_thread()["thread_id"]
    assert consume(agent.stream_chat(t2, "edit"))[-2][0] == "approval.required"


def test_modify_original_only_when_chosen(container, workspace):
    book(workspace / "Budget.xlsx")
    agent = container.agent
    script(container, [update(value=42)], "ok")
    t = agent.create_thread()["thread_id"]
    ap = consume(agent.stream_chat(t, "edit"))[-2][1]
    ev = consume(agent.stream_approve(t, ap["approval_id"], "approve",
                                      file_choices={ap["actions"][0]["call_id"]: "original"}))
    res = next(d for e, d in ev if e == "tool.result")
    assert res["ok"] and "on_copy" not in res
    assert cell(workspace / "Budget.xlsx") == 42 and not (workspace / "Budget_StarDesk_Copy.xlsx").exists()
    container.backup.undo(res["op_id"])  # still backed up and undoable
    assert cell(workspace / "Budget.xlsx") == 1
    # remembered: the next edit goes in place without asking
    script(container, [update(value=43)], "ok")
    assert "approval.required" not in [e for e, _ in consume(agent.stream_chat(t, "again"))]
    assert cell(workspace / "Budget.xlsx") == 43


def test_new_files_and_files_made_in_the_chat_do_not_ask(container, workspace):
    agent = container.agent
    script(container, [("excel_write_table", {"path": "new.xlsx", "rows": [[1]], "columns": ["a"]})],
           [update("new.xlsx", 3)], "ok")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent.stream_chat(t, "make and edit"))
    assert "approval.required" not in [e for e, _ in ev]
    assert not (workspace / "new_StarDesk_Copy.xlsx").exists()


def test_unattended_runs_always_use_a_copy(container, workspace):
    book(workspace / "Budget.xlsx")
    agent = container.agent
    script(container, [update(value=9)], "ok")
    t = agent.create_thread()["thread_id"]
    ev = consume(agent._run(t, {"messages": [__import__("langchain_core.messages", fromlist=["HumanMessage"])
                                             .HumanMessage("edit")]}, None, [], unattended=True))
    assert "approval.required" not in [e for e, _ in ev]
    assert cell(workspace / "Budget.xlsx") == 1 and cell(workspace / "Budget_StarDesk_Copy.xlsx") == 9


def test_copy_is_undoable_and_names_never_clobber(container, workspace):
    from tools import copyfirst

    book(workspace / "R.xlsx")
    book(workspace / "R_StarDesk_Copy.xlsx", 7)  # left over from another chat
    assert copyfirst.copy_name(workspace / "R.xlsx").name == "R_StarDesk_Copy_2.xlsx"
    agent = container.agent
    script(container, [update("R.xlsx", 1)], "ok")
    t = agent.create_thread()["thread_id"]
    ap = consume(agent.stream_chat(t, "edit"))[-2][1]
    assert ap["actions"][0]["file_choice"]["copy_name"] == "R_StarDesk_Copy_2.xlsx"
    consume(agent.stream_approve(t, ap["approval_id"], "approve"))
    assert cell(workspace / "R_StarDesk_Copy.xlsx") == 7
    ops = container.db.query("SELECT op_id FROM operations WHERE tool='work_on_copy' AND thread_id=?", (t,))
    assert len(ops) == 1


def test_target_detection(container, workspace):
    from tools import copyfirst
    from tools.base import ToolContext

    ctx = ToolContext(sandbox=container.sandbox, backup=container.backup, settings=container.settings)
    for n in ("a.xlsx", "b.docx", "c.pdf", "d.txt"):
        (workspace / n).write_bytes(b"x")
    assert copyfirst.target(ctx, "excel_update_cells", {"path": "a.xlsx"}, "edit")[0] == "path"
    assert copyfirst.target(ctx, "word_create", {"output_path": "b.docx"}, "overwrite")[0] == "output_path"
    assert copyfirst.target(ctx, "pdf_merge", {"output_path": "c.pdf"}, "overwrite")[0] == "output_path"
    assert copyfirst.target(ctx, "word_create", {"output_path": "new.docx"}, "create") is None
    assert copyfirst.target(ctx, "write_text_file", {"path": "d.txt"}, "overwrite") is None
    assert copyfirst.target(ctx, "excel_read_range", {"path": "a.xlsx"}, "read") is None


# ---------------- SQLite ----------------

def test_sqlite_wal_and_normal_sync(container):
    assert container.db.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert container.db.conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
    cp = container.agent._cp_conn
    assert cp.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert cp.execute("PRAGMA synchronous").fetchone()[0] == 1


# ---------------- 8 GB speed (SPEC §41.4) ----------------

def test_speed_flags_default_and_adapt_to_the_build(tmp_path, monkeypatch):
    import json

    from core.settings import SPEED_ARGS, Settings
    from llm.llama_manager import LlamaManager, adapt_args

    s = Settings(tmp_path / "a" / "config.json")
    assert s.get("llm.local.extra_args") == ["-fa", "-ctk", "q8_0", "-ctv", "q8_0"] == list(SPEED_ARGS)
    # an older config that saved [] gets them once; a user's own args are kept
    old = tmp_path / "b" / "config.json"
    old.parent.mkdir()
    old.write_text(json.dumps({"llm": {"local": {"extra_args": []}}}))
    assert Settings(old).get("llm.local.extra_args") == list(SPEED_ARGS)
    own = tmp_path / "c" / "config.json"
    own.parent.mkdir()
    own.write_text(json.dumps({"llm": {"local": {"extra_args": ["--mlock"]}}}))
    assert Settings(own).get("llm.local.extra_args") == ["--mlock"]
    # a user who cleared them after v2.9 keeps them cleared
    cleared = tmp_path / "d" / "config.json"
    cleared.parent.mkdir()
    cleared.write_text(json.dumps({"llm": {"local": {"extra_args": [], "extra_args_rev": 2}}}))
    assert Settings(cleared).get("llm.local.extra_args") == []

    new_help = "-fa, --flash-attn [on|off|auto]  -ctk, --cache-type-k TYPE  -ctv, --cache-type-v TYPE"
    assert adapt_args(list(SPEED_ARGS), new_help) == ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"]
    assert adapt_args(list(SPEED_ARGS), "-fa, --flash-attn  --cache-type-k  --cache-type-v") == list(SPEED_ARGS)
    assert adapt_args(list(SPEED_ARGS), "--cache-type-k --cache-type-v") == ["-ctk", "q8_0"]  # no FA: no q8 V cache
    assert adapt_args(["-fa", "off", "-c", "4096"], new_help) == ["-fa", "off", "-c", "4096"]

    # the command line the manager builds
    monkeypatch.setattr(LlamaManager, "_help", lambda self, b: new_help)
    llama = LlamaManager(s)
    llama.port = 1234
    cmd = llama._build_cmd(tmp_path / "llama-server", tmp_path / "m.gguf")
    assert cmd[-6:] == ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"]


def test_llama_server_runs_below_normal_priority(monkeypatch):
    import llm.llama_manager as lm

    assert lm.BELOW_NORMAL_PRIORITY_CLASS == 0x4000 and lm.CREATE_NO_WINDOW == 0x08000000
    src = __import__("inspect").getsource(lm.LlamaManager)
    assert "CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS" in src


def test_prompt_puts_dynamic_parts_last():
    from agent.prompts import system_prompt

    live = {"app": "excel", "label": "Book1.xlsx", "selection": "A1:B4"}
    a = system_prompt([{"path": "C:/w"}], [], False, "off", groups={"files", "excel"}, notes="[w]\nUse INR.",
                      project_block="\nProject memory: FY26 close.\n", style="short", live=live, today="Monday 1 June 2026")
    b = system_prompt([{"path": "C:/w"}], [], False, "off", groups={"files", "excel"}, notes="[w]\nUse INR.",
                      project_block="\nProject memory: FY26 close.\n", style="short", today="Tuesday 2 June 2026")
    order = [a.index(x) for x in ("You are Star Desk", "Rules:", "Tool tips:", "Approved workspace folders",
                                  "Workspace notes", "Project memory", "Answer length: SHORT", "Today is",
                                  "Live Office")]
    assert order == sorted(order)
    # a new day or a different open window only changes the tail: the shared prefix covers everything static
    cut = a.index("\nToday is")
    assert a[:cut] == b[:cut]
    q = system_prompt([{"path": "C:/w"}], [], False, "off", qwen3=True, today="x")
    assert q.endswith("/no_think")


def test_local_mode_gives_the_model_a_shorter_tool_result(container):
    from tools.base import LOCAL_RESULT_CHARS, MODEL_RESULT_CHARS, ToolResult

    assert LOCAL_RESULT_CHARS == 1800 * 3 < MODEL_RESULT_CHARS
    big = ToolResult(True, "rows", data={"rows": ["x" * 50] * 1000})
    assert len(big.for_model(LOCAL_RESULT_CHARS)) < LOCAL_RESULT_CHARS + 100
    agent = container.agent
    container.settings.update({"llm": {"mode": "local"}})
    from agent.service import RunHandle

    h = RunHandle("r", "t")
    assert agent._deps(h, None).extra["result_chars"] == LOCAL_RESULT_CHARS


def test_heavy_libraries_are_not_loaded_at_startup(tmp_path):
    import subprocess
    import sys

    code = ("import sys; from pathlib import Path; from api.app import Container, create_app; "
            f"c = Container(data=Path(r'{tmp_path}'), start_llama=False); create_app(c, token='x'); "
            "heavy = ['pandas', 'numpy', 'openpyxl', 'reportlab', 'rapidocr_onnxruntime', 'faster_whisper', "
            "'fastembed', 'onnxruntime', 'matplotlib']; print([m for m in heavy if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                         cwd=str(__import__("pathlib").Path(__file__).parents[1]))
    assert out.stdout.strip().splitlines()[-1] == "[]", out.stdout + out.stderr


def test_lazy_module_loads_on_first_use():
    import sys

    from core.lazy import lazy_module

    assert lazy_module("json") is sys.modules["json"]
    m = lazy_module("colorsys")
    sys.modules.pop("colorsys", None)
    assert m.rgb_to_hsv(1, 0, 0)[0] == 0.0


# ---------------- hardware guide (SPEC §41.5) ----------------

def test_recommendation_reports_hardware_and_capability(client):
    r = client.get("/api/models/recommendation").json()
    hw = r["hardware"]
    assert hw["ram_gb"] > 0 and hw["physical_cores"] >= 1 and hw["logical_cores"] >= hw["physical_cores"]
    assert set(hw["gpu"]) == {"names", "vulkan", "llama_gpu_build"}
    cap = r["capability"]
    assert [p["id"] for p in cap["profiles"]] == ["8gb_cpu", "16gb", "cloud"]
    assert sum(p["current"] for p in cap["profiles"]) == 1 and "model" in r  # old fields kept


def test_capability_profiles():
    from core.hardware import capability

    eight = capability({"ram_gb": 7.8, "physical_cores": 4, "gpu": {"vulkan": False}})
    assert eight["current"] == "8gb_cpu"
    p8 = next(p for p in eight["profiles"] if p["id"] == "8gb_cpu")
    assert "Excel cleanup" in p8["good"] and "Heavy scanned invoices" in p8["slow"]
    sixteen = capability({"ram_gb": 15.7, "physical_cores": 8, "gpu": {"vulkan": True, "llama_gpu_build": False}})
    assert sixteen["current"] == "16gb" and any("Vulkan build" in n for n in sixteen["notes"])
    low = capability({"ram_gb": 4, "physical_cores": 2, "gpu": {}})
    assert any("Cloud Mode" in n for n in low["notes"]) and any("2 CPU cores" in n for n in low["notes"])
    assert "Messy scanned invoices" in low["cloud_recommended_for"]
