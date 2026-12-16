# Third-party notices

Star Desk is proprietary software (see `LICENSE`). It includes or uses the open-source components below,
each under its own licence. The full licence texts ship inside each package (Python packages: the
`*.dist-info` folders in the app's `resources/backend/_internal`; npm packages: `node_modules/<name>/LICENSE`).

No component is under the AGPL. LGPL components (FFmpeg in PyAV, parts of Chromium) are dynamically linked
libraries. PDF handling uses pypdfium2/PDFium, pypdf and pdfplumber; PyMuPDF (AGPL-3.0) was removed in v2.9.

## Programs and models

| Component | Licence | Notes |
|---|---|---|
| llama.cpp (`llama-server`) | MIT | Local inference engine, bundled. |
| PDFium (inside pypdfium2) | BSD-3-Clause / Apache-2.0 | PDF rendering and text extraction (`pdfium.dll`). |
| FFmpeg libraries (inside PyAV) | LGPL-2.1-or-later | Dynamically linked shared libraries, used for meeting audio; replaceable by the user. |
| OpenCV (via rapidocr) | Apache-2.0 | Image handling for OCR. |
| RapidOCR ONNX models | Apache-2.0 | Offline OCR. |
| Qwen 2.5 / Qwen 3 models | Apache-2.0 | Downloaded by the user on first run; not shipped unless `-BundleModel` is used. |
| Whisper models (faster-whisper / CTranslate2 format) | MIT | Downloaded for meeting transcription and dictation. |
| Embedding model for document search (fastembed) | Apache-2.0 / MIT (per model card) | Downloaded or bundled for semantic search. |
| Electron | MIT | Includes Chromium (BSD-3-Clause and others; see `LICENSES.chromium.html` in the app folder). |

## Python packages (backend, `backend/requirements.txt`)

| Package | Version | Licence | Project |
|---|---|---|---|
| fastapi | 0.165.2 | MIT | https://github.com/fastapi/fastapi |
| uvicorn | 0.56.0 | BSD-3-Clause | https://github.com/Kludex/uvicorn/releases |
| pydantic | 2.14.4 | MIT | https://github.com/pydantic/pydantic |
| httpx | 0.29.0 | BSD-3-Clause | https://github.com/encode/httpx/blob/master/CHANGELOG.md |
| openai | 3.66.0 | Apache-2.0 | https://github.com/openai/openai-python |
| langgraph | 1.2.25 | MIT | https://docs.langchain.com/oss/python/langgraph/overview |
| langgraph-checkpoint-sqlite | 3.1.3 | MIT | https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-sqlite |
| langchain-core | 1.9.2 | MIT License | https://docs.langchain.com/ |
| langchain-openai | 1.8.8 | MIT License | https://docs.langchain.com/oss/python/integrations/providers/openai |
| openpyxl | 3.1.5 | MIT License | https://openpyxl.readthedocs.io |
| pandas | 3.1.2 | BSD-3-Clause | https://pandas.pydata.org |
| numpy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | https://numpy.org |
| pypdfium2 | 5.15.2 | BSD-3-Clause, Apache-2.0, dependency licenses | https://github.com/pypdfium2-team/pypdfium2 |
| pypdf | 6.21.4 | BSD-3-Clause | https://github.com/py-pdf/pypdf/issues |
| pdfplumber | 0.11.11 | MIT License | https://github.com/jsvine/pdfplumber |
| reportlab | 5.1.3 | BSD License | https://www.reportlab.com/ |
| rapidocr-onnxruntime | 1.4.4 | Apache-2.0 | https://github.com/RapidAI/RapidOCR |
| onnxruntime | 1.32.0 | MIT License | https://onnxruntime.ai |
| pillow | 13.0.0 | MIT-CMU | https://pillow.readthedocs.io/en/stable/releasenotes/index.html |
| Send2Trash | 2.2.0 | BSD-3-Clause | https://github.com/arsenetar/send2trash |
| psutil | 7.2.2 | BSD-3-Clause | https://github.com/giampaolo/psutil |
| python-docx | 1.2.0 | MIT License | https://github.com/python-openxml/python-docx/blob/master/HISTORY.rst |
| python-pptx | 1.0.2 | MIT License | https://github.com/scanny/python-pptx/blob/master/HISTORY.rst |
| lxml | 6.2.1 | BSD-3-Clause | https://lxml.de/ |
| XlsxWriter | 3.3.5 | BSD-2-Clause | https://github.com/jmcnamara/XlsxWriter |
| mcp | 2.3.0 | MIT License | https://modelcontextprotocol.io |
| jsonschema | 4.26.0 | MIT | https://github.com/python-jsonschema/jsonschema |
| pywin32 | 311 | PSF-2.0 | https://github.com/mhammond/pywin32 |
| uiautomation | 2.0.29 | Apache-2.0 | https://github.com/yinkaisheng/Python-UIAutomation-for-Windows |
| playwright (Python, with its bundled Node.js driver: MIT) | 1.66.0 | Apache-2.0 | https://github.com/microsoft/playwright-python |
| pywinauto (Windows only) | 0.6.9 | BSD-3-Clause | https://github.com/pywinauto/pywinauto |
| PyAutoGUI (Windows only; with PyMsgBox, PyTweening, PyScreeze, PyGetWindow, MouseInfo: BSD) | 0.9.54 | BSD-3-Clause | https://github.com/asweigart/pyautogui |
| PyYAML | 6.0.4 | MIT License | https://pyyaml.org/ |
| fastembed | 0.9.1 | Apache-2.0 | https://github.com/qdrant/fastembed |
| tokenizers | 0.23.3 | Apache Software License | https://github.com/huggingface/tokenizers |
| huggingface_hub | 1.33.0 | Apache Software License | https://github.com/huggingface/huggingface_hub |
| faster-whisper | 1.2.1 | MIT License | https://github.com/SYSTRAN/faster-whisper |
| ctranslate2 | 4.9.2 | MIT | https://opennmt.net |
| av | 18.1.1 | BSD-3-Clause | https://github.com/PyAV-Org/PyAV/issues |
| PyAudioWPatch | 0.2.12.9 | MIT | https://github.com/s0d3s/PyAudioWPatch |
| watchdog | 7.1.1 | Apache-2.0 | https://github.com/gorakhargosh/watchdog |
| matplotlib | 3.10.9 | Python Software Foundation License | https://matplotlib.org |

Transitive Python dependencies (e.g. starlette, anyio, pdfminer.six, et-xmlfile, tiktoken, jinja2) are MIT, BSD or
Apache-2.0 licensed; their licence files are included in the packaged backend.

## JavaScript packages (frontend runtime)

| Package | Version | Licence | Project |
|---|---|---|---|
| react | 18.3.1 | MIT | https://github.com/facebook/react |
| react-dom | 18.3.1 | MIT | https://github.com/facebook/react |
| zustand | 5.1.0 | MIT | https://github.com/pmndrs/zustand |
| electron | 37.10.3 | MIT | https://github.com/electron/electron |

Build-time tools (Vite, TypeScript, Tailwind CSS, esbuild, electron-builder, Vitest, PostCSS, Autoprefixer) are
MIT licensed and not shipped in the app.
