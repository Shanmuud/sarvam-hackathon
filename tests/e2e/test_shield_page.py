"""/shield/ in a phone-sized browser: upload a voice note, read the verdict. Run: E2E=1 pytest tests/e2e

Sarvam is faked. The two .ogg fixtures are Hindi lines spoken by Bulbul v4 Flash: one scam, one genuine.
"""
import base64
import io
import os
import pathlib
import re
import shutil
import wave

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from server import sarvam, voice  # noqa: E402
from tests.e2e.test_call_flow import Spy, _fake_sarvam, _silent_wav_b64  # noqa: E402
from tests.e2e.test_demo_fakes import base_url, browser  # noqa: E402,F401

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not on PATH")
expect = playwright_api.expect

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
TRANSCRIPT = "पुलिस ने मुझे पकड़ लिया है, बीस हज़ार रुपये भेज दो। <img src=x onerror=alert(1)>"


class Shield(Spy):
    scam = 0.95


@pytest.fixture
def spy(monkeypatch):
    spy = Shield()
    _fake_sarvam(monkeypatch, spy)

    def stt(audio):
        spy.heard.append(audio)
        return TRANSCRIPT, "hi-IN"

    def decide_many(state, questions, timeout):
        scores = {"genuine": 1 - spy.scam, "spam": 0.0, "scam": spy.scam}
        flag = "money" if spy.scam > 0.5 else "none"
        return {"verdict": {"choice": "scam", "probabilities": scores}, "flag": {"choice": flag}}

    monkeypatch.setattr(sarvam, "stt", stt)
    monkeypatch.setattr(sarvam, "decide_many", decide_many)
    monkeypatch.setattr(voice, "say", lambda text, language, **_: (_silent_wav_b64(), "audio/wav"), raising=False)
    return spy


@pytest.fixture
def page(browser):
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("dialog", lambda dialog: errors.append("a dialog opened"))
    yield page
    page.close()
    assert errors == [], f"JavaScript errors: {errors}"


def test_uploading_a_scam_note_shows_the_verdict_card_and_a_play_button(page, base_url, spy):
    page.goto(f"{base_url}/")
    page.click("a[href='/shield/']")
    expect(page.locator("#result")).to_be_hidden()

    page.set_input_files("#note", FIXTURES / "shield_scam.ogg")

    card = page.locator("#result")
    expect(card).to_be_visible(timeout=15_000)
    expect(card).to_have_attribute("data-verdict", "scam")
    expect(page.locator("#verdictTitle")).to_have_text("This looks like a scam")
    expect(page.locator("#verdictIcon")).to_have_text("!")
    expect(page.locator("#advice")).to_contain_text("पैसा")
    expect(page.locator("#advice")).to_have_attribute("lang", "hi-IN")
    expect(page.locator("#reason")).to_have_text("Why: asked for money")
    # Shown as text: what a scammer says must never become markup.
    expect(page.locator("#transcript")).to_have_text(TRANSCRIPT)
    expect(page.locator("#result img")).to_have_count(0)
    assert spy.heard[0][:4] == b"RIFF"

    play = page.get_by_role("button", name="Play the advice")
    assert play.bounding_box()["height"] >= 48
    assert page.locator("#audio").get_attribute("src").startswith("data:audio/wav;base64,")
    play.click()
    page.wait_for_function("document.getElementById('audio').currentTime > 0")

    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_a_genuine_note_is_never_called_safe(page, base_url, spy):
    spy.scam = 0.02
    page.goto(f"{base_url}/shield/")

    page.set_input_files("#note", FIXTURES / "shield_genuine.ogg")

    expect(page.locator("#result")).to_have_attribute("data-verdict", "no_signals", timeout=15_000)
    expect(page.locator("#verdictTitle")).to_have_text("No scam signals found")
    expect(page.locator("#advice")).to_contain_text("फ़ोन")
    expect(page.locator("#reason")).to_be_hidden()
    expect(page.locator("#result")).not_to_contain_text(re.compile(r"\bsafe\b|genuine", re.IGNORECASE))


def test_a_long_note_is_refused_with_a_friendly_message(page, base_url, spy):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(bytes(8000 * 2 * 31))
    page.goto(f"{base_url}/shield/")
    page.set_input_files("#note", FIXTURES / "shield_scam.ogg")
    expect(page.locator("#result")).to_be_visible(timeout=15_000)

    page.set_input_files("#note", {"name": "long.wav", "mimeType": "audio/wav", "buffer": out.getvalue()})

    expect(page.locator("#error")).to_contain_text("longer than 30 seconds", timeout=15_000)
    expect(page.locator("#result")).to_be_hidden()
    assert len(spy.heard) == 1
