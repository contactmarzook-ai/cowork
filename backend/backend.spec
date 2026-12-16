# -*- mode: python ; coding: utf-8 -*-
# PyInstaller --onedir spec for the Cowork Desktop backend sidecar (SPEC §11.1).
#   cd backend && pyinstaller backend.spec --noconfirm --clean
# Output: backend/dist/cowork-backend/cowork-backend.exe (+ _internal/)
# Verify: dist/cowork-backend/cowork-backend.exe --self-test
import sys

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

datas = [("llm/catalog.json", "llm"), ("skills_builtin", "skills_builtin")]
binaries = []
hiddenimports = []

# Packages with data files (ONNX OCR models, fonts, encodings) or dynamic imports.
for pkg in (
    "rapidocr_onnxruntime",  # bundled det/rec/cls ONNX models + config.yaml
    "onnxruntime",
    "langgraph",
    "langgraph.checkpoint.sqlite",
    "langchain_core",
    "langchain_openai",
    "openai",
    "tiktoken",
    "tiktoken_ext",
    "reportlab",
    "pdfplumber",
    "pdfminer",
    "pypdfium2",  # v2.9 (SPEC §41.1): collect_all bundles pdfium.dll / libpdfium next to the package
    "pypdfium2_raw",
    "pypdfium2_cfg",
    "pypdf",
    "openpyxl",
    "send2trash",
    "uiautomation",  # v2.7 desktop control (Windows only; skipped elsewhere)
    # v2.10 visual flows (SPEC §42): Playwright ships its Node driver as package data; pywinauto / PyAutoGUI are
    # Windows only (skipped elsewhere)
    "playwright",
    "pywinauto",
    "comtypes",
    "pyautogui",
    "pymsgbox",
    "pytweening",
    "pyscreeze",
    "pygetwindow",
    "mouseinfo",
    "docx",  # python-docx: default.docx template + XML parts
    "pptx",  # python-pptx: default.pptx template
    "lxml",
    "jsonschema",
    "jsonschema_specifications",  # ships its metaschemas as data files
    # v1.6 offline RAG (SPEC §21.2): ONNX text embeddings
    "fastembed",
    "tokenizers",
    "huggingface_hub",
    "py_rust_stemmers",
    "mmh3",
    # v1.7 offline speech-to-text (SPEC §22.2): faster-whisper + CTranslate2 (CPU int8) + PyAV decoder.
    # The Whisper model itself is downloaded later in Settings → Models, so the installer stays lean.
    "faster_whisper",  # includes assets/silero_vad*.onnx used by vad_filter
    "ctranslate2",
    "av",
    # live meeting recorder (SPEC §26.1): PortAudio with WASAPI loopback; Windows only (skipped elsewhere)
    "pyaudiowpatch",
):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as e:  # optional packages
        print(f"[backend.spec] skip {pkg}: {e}")

# v2.9: pandas / numpy / openpyxl are imported lazily via core.lazy (a string import PyInstaller cannot see)
hiddenimports += ["pandas", "numpy", "openpyxl.styles", "openpyxl.utils", "openpyxl.chart"]
hiddenimports += collect_submodules("uvicorn")
# v1.8 hot folders (SPEC §23.1): watchdog picks its observer (Windows ReadDirectoryChangesW) at runtime
hiddenimports += collect_submodules("watchdog")
# MCP client SDK (SPEC §16): everything except mcp.cli (needs typer, which we do not ship)
hiddenimports += collect_submodules("mcp", filter=lambda n: not n.startswith("mcp.cli"))
datas += collect_data_files("mcp")
hiddenimports += [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "aiosqlite",
    # our own top-level packages (imported lazily in places)
    "api.app", "agent.graph", "agent.service", "agent.prompts", "core.db", "core.errors", "core.paths",
    "core.settings", "llm.llama_manager", "llm.models", "llm.router", "llm.mock", "security.backup",
    "security.sandbox", "security.secrets", "tools.base", "tools.excel", "tools.files", "tools.outlook",
    "tools.pdf_ocr", "tools.preview", "tools.word", "tools.ppt",
    "tools.mcp_client", "tools.office_live", "core.skills", "core.memory",
    "core.notify", "core.scheduler", "core.rag", "core.brand", "tools.batch",
    "security.pii_guard", "tools.audio", "llm.speech_models",
    "core.hot_folders", "core.email_triggers", "core.deliverables", "agent.planning", "core.packs", "tools.diff_docs",
    "core.audit", "core.observability", "core.doctor", "core.support_bundle", "core.meeting_recorder", "core.flows", "core.lowram", "agent.flow_runner", "core.startup", "yaml", "devtools.fake_office", "devtools.mcp_echo_server",
    # v2.1 code runner, isolation and richer documents (SPEC §32)
    "tools.code_runner", "tools.excel_rich", "tools.word_review", "security.isolation", "security.code_sandbox",
    "matplotlib", "matplotlib.pyplot", "matplotlib.backends.backend_agg",
    # v2.2 projects, dictation, first run (SPEC §33)
    "core.projects", "core.dictation", "core.first_run", "tools.project_memory",
    "core.online", "core.oauth", "tools.web", "tools.connectors", "tools.helpers",
    "core.policy", "core.updates", "quality", "quality.tasks", "quality.runner", "core.team_report",
    "tools.code_assist", "tools.desktop", "core.teams_chat", "urllib.robotparser",
    "cryptography.hazmat.primitives.asymmetric.ed25519", "cryptography.hazmat.primitives.serialization",
    "mcp.client.streamable_http", "mcp.shared._httpx_utils",
]
if sys.platform == "win32":
    hiddenimports += ["win32com", "win32com.client", "pythoncom", "pywintypes", "win32timezone", "win32crypt",
                      "win32job", "win32api", "win32con", "winreg", "win32gui", "win32process"]

a = Analysis(
    ["main.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "IPython", "pytest", "notebook", "jupyter", "PyQt5", "PySide6", "torch",
              "tensorflow"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="cowork-backend",
    debug=False,
    strip=False,
    upx=False,
    # console=True keeps stdout/stderr usable (Electron spawns it hidden with windowsHide)
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="cowork-backend")
