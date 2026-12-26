"""Shared fixtures for the caller and demo browser tests: the real app with Sarvam faked.

No test here; pytest collects the name, finds nothing to run.
"""
import json
import threading
import time

import pytest
import uvicorn

from server import sarvam
from server.app import create_app
from tests.e2e.test_call_flow import Spy, _fake_sarvam

REPLY = "సరే అండి, ఎవరు మాట్లాడుతున్నారు?"


@pytest.fixture
def spy(monkeypatch):
    spy = Spy()
    _fake_sarvam(monkeypatch, spy)

    def chat(messages, model=None):
        if "You summarise" in messages[0]["content"]:
            return '{"who": "Sample", "what": "A sample call", "two_line": "One.\\nTwo."}'
        return json.dumps({"reply": REPLY, "done": False}, ensure_ascii=False)

    monkeypatch.setattr(sarvam, "chat", chat)
    monkeypatch.setattr(sarvam, "translate", lambda text, language: f"తెలుగు: {text}")
    return spy


@pytest.fixture
def base_url(spy, tmp_path):
    server = uvicorn.Server(
        uvicorn.Config(create_app(data_dir=tmp_path / "calls"), host="127.0.0.1", port=0, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "the app server did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join(10)


@pytest.fixture
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except playwright_api.Error:
            browser = playwright.chromium.launch(channel="chrome")
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    page = browser.new_page(viewport={"width": 1920, "height": 1080})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page
    page.close()
    assert errors == [], f"JavaScript errors: {errors}"
