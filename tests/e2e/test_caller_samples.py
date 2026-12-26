"""The one-click sample callers, in a real browser with no microphone. Run: E2E=1 pytest tests/e2e"""
import json
import os
import pathlib

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from server import sarvam, voice  # noqa: E402
from tests.e2e.test_demo_fakes import REPLY, base_url, browser, page, spy  # noqa: E402,F401

expect = playwright_api.expect

CLIPS = pathlib.Path(__file__).resolve().parents[2] / "web" / "caller" / "clips"


def clip(name):
    return (CLIPS / f"{name}.wav").read_bytes()


@pytest.mark.parametrize("scenario, lines", [("kyc", 3), ("delivery", 3), ("arrest", 3)])
def test_one_click_sends_each_bundled_line_to_the_turn_endpoint(page, base_url, spy, scenario, lines):
    uploads = []
    page.on("request", lambda request: request.url.endswith("/turn") and uploads.append(request.url))
    page.goto(f"{base_url}/caller/")

    page.click(f"[data-scenario='{scenario}']")

    expect(page.locator("#transcript .line-caller")).to_have_count(lines, timeout=90_000)
    assert spy.heard == [clip(f"{scenario}-{n}") for n in range(1, lines + 1)]
    assert len(uploads) == lines
    expect(page.locator("#hint")).to_contain_text("Sample finished", timeout=15_000)


def test_sample_calls_never_ask_for_the_microphone(page, base_url):
    page.add_init_script(
        "navigator.mediaDevices.getUserMedia = () => { window.askedForMic = true; return new Promise(() => {}); };"
    )
    page.goto(f"{base_url}/caller/")

    page.click("[data-scenario='kyc']")

    expect(page.locator("#transcript .line-caller")).to_have_count(1, timeout=30_000)
    assert page.evaluate("window.askedForMic") is None


def test_an_owner_reply_sent_between_delivery_lines_is_spoken_to_the_caller(page, base_url):
    page.goto(f"{base_url}/caller/")
    page.click("[data-scenario='delivery']")
    agent = page.locator("#transcript .line-agent span:not(.dots)")
    expect(agent).to_have_count(2, timeout=30_000)

    call_id = page.request.get(f"{base_url}/api/calls").json()[0]["call_id"]
    sent = page.request.post(
        f"{base_url}/api/calls/{call_id}/owner_message", data={"text": "Leave it with the security guard"}
    )

    assert sent.ok
    expect(agent).to_have_count(3, timeout=30_000)
    assert agent.nth(1).text_content() == REPLY
    assert agent.nth(2).text_content() == "తెలుగు: Leave it with the security guard"


def test_holding_the_mic_takes_over_from_the_sample(page, base_url, spy):
    page.add_init_script("navigator.mediaDevices.getUserMedia = () => new Promise(() => {});")
    page.goto(f"{base_url}/caller/")
    page.click("[data-scenario='delivery']")
    expect(page.locator("#transcript .line-caller")).to_have_count(1, timeout=30_000)
    expect(page.locator(".phone")).to_have_attribute("data-state", "ready", timeout=15_000)

    page.locator("#micButton").click()
    page.wait_for_timeout(12_000)  # Longer than the gap before the next sample line.

    assert len(spy.heard) == 1
    expect(page.locator("#transcript .line-caller")).to_have_count(1)


def test_hanging_up_stops_the_sample(page, base_url, spy):
    page.goto(f"{base_url}/caller/")
    page.click("[data-scenario='kyc']")
    expect(page.locator(".phone")).to_have_attribute("data-state", "clip", timeout=30_000)

    page.click("#hangupButton")
    page.wait_for_timeout(8_000)

    assert spy.heard == []
    expect(page.locator(".phone")).to_have_attribute("data-state", "idle")


def test_mock_mode_offers_no_sample_callers(page, base_url):
    page.goto(f"{base_url}/caller/?mock=1")

    expect(page.locator("#callButton")).to_be_visible()
    expect(page.locator("[data-scenario='kyc']")).to_be_hidden()


LONG_REPLY = "సరే అండి, మీ మెసేజ్ ఓనర్‌కి చెప్తాను. దయచేసి మీ పేరు మరియు ఏ పని మీద కాల్ చేశారో చెప్పండి."


# The demo draws the caller page about 470 and 540 pixels tall in these windows.
@pytest.mark.parametrize("width, height", [(900, 620), (1280, 620)])
def test_the_newest_subtitle_is_whole_in_a_small_demo_window(page, base_url, monkeypatch, width, height):
    monkeypatch.setattr(sarvam, "chat", lambda messages, model=None: json.dumps({"reply": LONG_REPLY, "done": False}))
    # Without this, a developer's .env shows the demo's Compare voices panel, which shrinks the caller
    # frame below this subtitle's height (a known gap at 900x620).
    monkeypatch.setenv(voice.MODEL_KEY, voice.FLASH_MODEL)
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{base_url}/demo/")
    caller = page.frame_locator("#callerFrame")

    caller.locator("[data-scenario='kyc']").click()

    expect(caller.locator("#transcript .line-agent span:not(.dots)")).to_have_count(2, timeout=30_000)
    expect(caller.locator("#transcript .line").last).to_be_in_viewport(ratio=0.99)
    expect(caller.locator("#languageChip")).to_be_in_viewport(ratio=0.99)
    for selector in ("#micButton", "#hangupButton"):
        expect(caller.locator(selector)).to_be_in_viewport(ratio=0.99)


@pytest.mark.parametrize("width, height", [(320, 568), (400, 500)])
def test_the_call_buttons_stay_on_screen_on_a_very_small_phone(page, base_url, width, height):
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{base_url}/caller/")

    page.click("[data-scenario='kyc']")

    expect(page.locator("#transcript .line-caller")).to_have_count(1, timeout=30_000)
    for selector in ("#micButton", "#hangupButton", "#transcript .line >> nth=-1"):
        expect(page.locator(selector)).to_be_in_viewport(ratio=0.99)


def failing_turns(page, fails):
    """Answers 500 to the turn requests numbered in fails (from 1) and passes the rest to the app."""
    sent = []

    def handle(route):
        sent.append(route.request.url)
        if len(sent) in fails:
            route.fulfill(status=500, body="broken")
        else:
            route.continue_()

    page.route("**/turn", handle)
    return sent


def test_a_failed_turn_sends_the_same_line_once_more(page, base_url, spy):
    sent = failing_turns(page, fails={1})
    page.goto(f"{base_url}/caller/")

    page.click("[data-scenario='kyc']")

    expect(page.locator("#transcript .line-caller")).to_have_count(3, timeout=90_000)
    assert spy.heard == [clip(f"kyc-{n}") for n in (1, 2, 3)]  # nothing was skipped
    assert len(sent) == 4


def test_a_line_that_fails_twice_stops_the_sample(page, base_url, spy):
    sent = failing_turns(page, fails={1, 2, 3, 4})
    page.goto(f"{base_url}/caller/")

    page.click("[data-scenario='kyc']")

    expect(page.locator("#hint")).to_have_text("Hang up and try the sample again", timeout=30_000)
    page.wait_for_timeout(8_000)  # Longer than the gap before another attempt.
    assert len(sent) == 2
    assert spy.heard == []


def test_each_line_gets_its_own_retry(page, base_url, spy):
    sent = failing_turns(page, fails={1, 3})  # the first try of the first line and of the second
    page.goto(f"{base_url}/caller/")

    page.click("[data-scenario='kyc']")

    expect(page.locator("#hint")).to_contain_text("Sample finished", timeout=90_000)
    assert spy.heard == [clip(f"kyc-{n}") for n in (1, 2, 3)]
    assert len(sent) == 5


def test_a_clip_that_cannot_be_loaded_says_so_and_sends_nothing(page, base_url):
    sent = failing_turns(page, fails=set())
    page.route("**/caller/clips/*", lambda route: route.fulfill(status=404, body="missing"))
    page.goto(f"{base_url}/caller/")

    page.click("[data-scenario='kyc']")

    expect(page.locator("#hint")).to_have_text("Hang up and try the sample again", timeout=30_000)
    assert sent == []
