"""A whole call in a real browser: fake microphone -> MediaRecorder webm -> backend -> dashboard.

Runs only when asked: E2E=1 pytest tests/e2e -s      (Sarvam faked, no key, no credits)
                      E2E_REAL_SARVAM=1 pytest tests/e2e -s   (real Sarvam, spends credits)
"""
import array
import base64
import io
import math
import os
import pathlib
import shutil
import sys
import threading
import time
import wave

import pytest

REAL = os.environ.get("E2E_REAL_SARVAM") == "1"
if not (REAL or os.environ.get("E2E") == "1"):
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip(
    "playwright.sync_api", reason="Playwright is not installed: pip install -r requirements-dev.txt"
)

import requests  # noqa: E402
import uvicorn  # noqa: E402

from server import sarvam  # noqa: E402
from server.app import create_app  # noqa: E402

# A mark, not a module-level skip, so that `pytest tests/e2e` still exits 0.
pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not on PATH")
expect = playwright_api.expect

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "caller.wav"
WEBM_MAGIC = b"\x1a\x45\xdf\xa3"
TIMEOUT_MS = 90_000 if REAL else 15_000

FAKE_TRANSCRIPT = "मैं रमेश हूँ, आपका कूरियर लाया हूँ।"
FAKE_REPLY = "ठीक है, मैं बता दूँगा। धन्यवाद।"
# The fixture says "I am Ramesh, I have brought your courier". Codemix may spell courier in Latin.
HEARD_WORDS = ("रमेश", "कूरियर", "कोरियर", "courier", "ramesh")


def _silent_wav_b64(seconds: float = 1.0) -> str:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(bytes(int(8000 * seconds) * 2))
    return base64.b64encode(out.getvalue()).decode("ascii")


class Spy:
    """What reached the Sarvam wrapper. Checked in the test body, not on the server thread."""

    def __init__(self):
        self.heard: list[bytes] = []  # audio given to sarvam.stt
        self.uploads: list[str] = []  # real mode: MIME type of each upload to Saaras
        self.transcripts: list[str] = []
        self.real_requests: list[str] = []  # mock mode: URLs that tried to leave the process


def _fake_sarvam(monkeypatch, spy: Spy) -> None:
    def no_network(session, method, url, *args, **kwargs):
        spy.real_requests.append(url)
        raise requests.ConnectionError("the mock run must not use the network")

    # A dummy key keeps the real one in .env unread, and lets a missed stub reach the guard above.
    monkeypatch.setenv("SARVAM_API_KEY", "e2e-dummy-key")
    monkeypatch.setattr(requests.Session, "request", no_network)

    def stt(audio):
        spy.heard.append(audio)
        spy.transcripts.append(FAKE_TRANSCRIPT)
        return FAKE_TRANSCRIPT, "hi-IN"

    def chat(messages, model=None):
        if "You summarise" in messages[0]["content"]:
            return '{"who": "Ramesh", "what": "Courier delivery", "two_line": "Ramesh called.\\nHe has a courier."}'
        return '{"reply": "%s", "done": true}' % FAKE_REPLY

    verdict = {"choice": "genuine", "probabilities": {"genuine": 0.9, "spam": 0.06, "scam": 0.04}}

    def decide(state, question_id, instructions, criteria):
        return verdict

    def decide_many(state, questions, timeout):
        return {"verdict": verdict, "flag": {"choice": "none"}}

    monkeypatch.setattr(sarvam, "stt", stt)
    monkeypatch.setattr(sarvam, "chat", chat)
    monkeypatch.setattr(sarvam, "decide", decide)
    monkeypatch.setattr(sarvam, "decide_many", decide_many)
    monkeypatch.setattr(sarvam, "translate", lambda text, language: text)
    monkeypatch.setattr(sarvam, "tts", lambda text, language, cache_dir: _silent_wav_b64())


def _spy_on_real_sarvam(monkeypatch, spy: Spy) -> None:
    real_stt, real_transcribe = sarvam.stt, sarvam._transcribe

    def stt(audio):
        spy.heard.append(audio)
        text, language = real_stt(audio)
        spy.transcripts.append(text)
        return text, language

    def transcribe(audio):
        spy.uploads.append(sarvam._audio_type(audio)[1])
        return real_transcribe(audio)

    monkeypatch.setattr(sarvam, "stt", stt)
    monkeypatch.setattr(sarvam, "_transcribe", transcribe)


@pytest.fixture
def spy(monkeypatch):
    spy = Spy()
    (_spy_on_real_sarvam if REAL else _fake_sarvam)(monkeypatch, spy)
    return spy


@pytest.fixture
def base_url(spy, tmp_path):
    """The real app on a free port, in this process so the patches above apply."""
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
def page():
    with playwright_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(args=[
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-audio-capture={FIXTURE}",
                "--autoplay-policy=no-user-gesture-required",
            ])
        except playwright_api.Error as error:
            if "Executable doesn't exist" not in str(error):
                raise
            pytest.skip("Chromium is not downloaded: python -m playwright install chromium")
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        yield page
        browser.close()
        assert not errors, f"JavaScript errors: {errors}"


def _seconds_and_loudness(wav: bytes) -> tuple[int, int, float, float]:
    with wave.open(io.BytesIO(wav)) as w:
        rate, channels, frames = w.getframerate(), w.getnchannels(), w.getnframes()
        samples = array.array("h", w.readframes(frames))
    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0
    return rate, channels, frames / rate, rms


def _say(text: str) -> None:
    """Print for the proof log, surviving a Windows console that is not UTF-8."""
    encoding = sys.stdout.encoding or "utf-8"
    print(text.encode(encoding, "backslashreplace").decode(encoding), flush=True)


def test_call_from_fake_microphone_to_dashboard(page, base_url, spy):
    with wave.open(str(FIXTURE)) as w:
        hold_seconds = w.getnframes() / w.getframerate() + 0.4  # one full loop of the microphone file

    page.goto(f"{base_url}/caller/")
    page.click("#callButton")
    phone = page.locator(".phone")
    expect(phone).to_have_attribute("data-state", "ready", timeout=TIMEOUT_MS)

    page.locator("#micButton").hover()
    page.mouse.down()
    expect(phone).to_have_attribute("data-state", "recording")
    page.wait_for_timeout(hold_seconds * 1000)
    page.mouse.up()

    # The transcript and the agent's reply show up as subtitles (greeting + reply).
    caller_line = page.locator("#transcript .line-caller span")
    agent_lines = page.locator("#transcript .line-agent span:not(.dots)")
    expect(agent_lines).to_have_count(2, timeout=TIMEOUT_MS)
    expect(caller_line).to_have_count(1)
    heard = caller_line.text_content()
    reply = agent_lines.nth(1).text_content()

    assert len(spy.heard) == 1
    audio = spy.heard[0]
    assert audio[:4] == WEBM_MAGIC, f"the browser did not send webm: {audio[:8]!r}"
    assert sarvam._audio_type(audio) == ("turn.webm", "audio/webm")
    wav = sarvam._to_wav(audio)
    assert wav, "ffmpeg could not convert the browser's webm"
    rate, channels, seconds, rms = _seconds_and_loudness(wav)
    assert (rate, channels) == (16000, 1)
    assert hold_seconds - 1 < seconds < hold_seconds + 1.5
    assert rms > 100, "the recording is silent: the fake microphone did not play the fixture"
    _say(f"\nPROOF browser webm reached STT: {len(audio)} bytes, EBML magic {audio[:4].hex()}; "
         f"ffmpeg -> wav {rate} Hz mono, {seconds:.2f} s, RMS {rms:.0f}")

    if REAL:
        assert spy.uploads[0] == "audio/webm"
        assert any(word in heard.lower() for word in HEARD_WORDS), f"unexpected transcript: {heard!r}"
        _say(f"PROOF real Saaras uploads: {spy.uploads}; transcript: {heard}")
        _say(f"PROOF real agent reply: {reply}")
    else:
        assert heard == FAKE_TRANSCRIPT
        assert reply == FAKE_REPLY

    # Hang up unless the agent already said goodbye and the page is closing by itself.
    page.wait_for_function(
        "['ready', 'idle'].includes(document.querySelector('.phone').dataset.state)", timeout=TIMEOUT_MS
    )
    if phone.get_attribute("data-state") == "ready":
        page.click("#hangupButton")
    expect(phone).to_have_attribute("data-state", "idle")

    page.goto(f"{base_url}/dashboard/")
    item = page.locator("#history .history-item")
    expect(item).to_have_count(1, timeout=TIMEOUT_MS)
    # Waits for the summary too: the dashboard polls until it is written.
    expect(item.locator(".row .verdict")).not_to_have_text("Checking", timeout=TIMEOUT_MS)
    item.locator(".row").click()
    expect(item.locator(".bubble.caller p")).to_be_visible()
    expect(item.locator(".bubble.caller p")).to_have_text(heard)
    if not REAL:
        expect(item.locator(".row-who")).to_have_text("Ramesh")
        expect(item.locator(".row .verdict")).to_have_text("No scam signals detected")
    _say(f"PROOF dashboard shows the call: {item.locator('.row .verdict').text_content()} - "
         f"{item.locator('.row-who').text_content()}")
    assert spy.real_requests == [], "a Sarvam call is not stubbed and would have spent credits"
