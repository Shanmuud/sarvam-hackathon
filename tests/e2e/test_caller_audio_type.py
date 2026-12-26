"""The caller page labels each reply's audio with its real type. Run: E2E=1 pytest tests/e2e"""
import base64
import json
import os

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from tests.e2e.test_demo_fakes import base_url, browser, page, spy  # noqa: E402,F401

# Records the type of everything the page tries to play.
RECORD_PLAYED = """
window.played = [];
const play = HTMLMediaElement.prototype.play;
HTMLMediaElement.prototype.play = function () { window.played.push(this.src.split(';')[0]); return play.call(this); };
navigator.mediaDevices.getUserMedia = () => new Promise(() => {});
"""


@pytest.mark.parametrize("audio, declared, expected", [
    (b"ID3\x04\x00\x00\x00\x00\x00\x00", None, "data:audio/mpeg"),
    (b"\xff\xfb\x90\x64\x00\x00\x00\x00", None, "data:audio/mpeg"),
    (b"\xff\xe3\x18\xc4\x00\x00\x00\x00", None, "data:audio/mpeg"),
    (b"OggS\x00\x02\x00\x00", None, "data:audio/ogg"),
    (b"RIFF\x24\x00\x00\x00WAVE", None, "data:audio/wav"),
    (b"ID3\x04\x00\x00\x00\x00\x00\x00", "audio/aac", "data:audio/aac"),
])
def test_a_reply_is_played_as_the_type_it_is(page, base_url, audio, declared, expected):
    reply = {"call_id": "abc", "reply_text": "Haan ji?", "language": "hi-IN",
             "reply_audio_b64": base64.b64encode(audio).decode("ascii")}
    if declared:
        reply["reply_audio_mime"] = declared
    page.route("**/api/calls", lambda route: route.fulfill(content_type="application/json", body=json.dumps(reply)))
    page.add_init_script(RECORD_PLAYED)
    page.goto(f"{base_url}/caller/")

    page.click("#callButton")

    # The first thing played is the silent wav that unlocks audio; the reply follows.
    page.wait_for_function("window.played.length >= 2", timeout=15_000)
    assert page.evaluate("window.played[1]") == expected
