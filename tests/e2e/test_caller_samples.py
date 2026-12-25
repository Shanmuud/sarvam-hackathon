"""The one-click sample callers, in a real browser with no microphone. Run: E2E=1 pytest tests/e2e"""
import os
import pathlib

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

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
