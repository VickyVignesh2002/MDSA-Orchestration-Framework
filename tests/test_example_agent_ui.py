"""Security tests for the example web UI in examples/ollama_agents."""

import importlib.util
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

UI_PATH = Path(__file__).resolve().parents[1] / "examples/ollama_agents/ui_app.py"


@pytest.fixture(scope="module")
def ui():
    spec = importlib.util.spec_from_file_location("example_agent_ui", UI_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cross_site_posts_are_rejected(ui):
    client = TestClient(ui.app, base_url="http://localhost:7860")
    body = '{"query": "<img src=x onerror=alert(1)>"}'
    json_type = {"Content-Type": "application/json"}
    evil = {"Origin": "https://evil.example"}

    assert client.post("/api/query", content=body, headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.post("/api/query", content=body).status_code == 415
    assert client.post("/api/query", content=body, headers={**json_type, **evil}).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    # A request from the page itself gets through to the handler.
    same = {**json_type, "Origin": "http://localhost:7860"}
    assert client.post("/api/query", content='{"query": ""}', headers=same).json() == {"error": "empty query"}


def test_markup_templates_are_auto_escaped(ui):
    """Every template literal that starts with a tag must use the html`` helper."""
    assert "const html = " in ui.HTML
    assert not re.findall(r"(?:=|\?|=>|\()\s*`\s*<", ui.HTML)
