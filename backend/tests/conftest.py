from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))


@pytest.fixture(autouse=True)
def _isolated_data(tmp_path, monkeypatch):
    data = tmp_path / "appdata"
    data.mkdir()
    monkeypatch.setenv("COWORK_DATA_DIR", str(data))
    monkeypatch.delenv("COWORK_DEV", raising=False)
    monkeypatch.setenv("COWORK_LLAMA_BIN", str(tmp_path / "no-such-llama"))
    monkeypatch.setenv("COWORK_RESOURCES_DIR", str(tmp_path / "resources"))
    yield


@pytest.fixture
def workspace(tmp_path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


@pytest.fixture
def ctx(tmp_path, workspace):
    from core.db import Database
    from core.settings import Settings
    from security.backup import BackupService
    from security.sandbox import Sandbox
    from tools.base import ToolContext, load_all_tools

    load_all_tools()
    settings = Settings(tmp_path / "appdata" / "config.json")
    sandbox = Sandbox([str(workspace)])
    return ToolContext(sandbox=sandbox, backup=BackupService(Database(tmp_path / "appdata" / "t.db"), sandbox),
                       settings=settings)


@pytest.fixture
def container(tmp_path, workspace):
    from api.app import Container

    c = Container(data=tmp_path / "appdata", start_llama=False)
    c.settings.add_workspace(str(workspace.resolve()), "ws", "local")
    return c


@pytest.fixture
def client(container):
    from fastapi.testclient import TestClient

    from api.app import create_app

    app = create_app(container, token="t0k")
    with TestClient(app, headers={"X-Cowork-Token": "t0k"}) as tc:
        tc.container = container
        yield tc


def parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for block in text.split("\n\n"):
        ev, data = None, []
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if ev:
            events.append((ev, json.loads("\n".join(data)) if data else {}))
    return events


def make_xlsx(path: Path, rows: list[list], sheet: str = "Data") -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for r in rows:
        ws.append(r)
    wb.save(path)
    return path


def text_image(path: Path, lines: list[str], size=(1400, 600)) -> Path:
    """Render crisp text to an image (a 'scan')."""
    from PIL import Image, ImageDraw, ImageFont

    im = Image.new("RGB", size, "white")
    d = ImageDraw.Draw(im)
    font = None
    for cand in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf"):
        if Path(cand).exists():
            font = ImageFont.truetype(cand, 44)
            break
    font = font or ImageFont.load_default(size=44)
    y = 40
    for line in lines:
        d.text((60, y), line, fill="black", font=font)
        y += 90
    im.save(path)
    return path
