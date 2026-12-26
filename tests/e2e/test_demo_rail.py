"""The product rail and the voice comparison on /demo/. Run: E2E=1 pytest tests/e2e"""
import base64
import io
import json
import os
import re
import wave

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from tests.e2e.test_demo_fakes import base_url, browser, page, spy  # noqa: E402,F401

expect = playwright_api.expect

PRODUCTS = ("saaras", "llm", "bulbul", "tts", "prism", "translate")
COMPARE = "**/api/demo/tts-compare*"


def lit(page, product):
    return page.locator(f"[data-product='{product}']")


def silent_wav_b64():
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(bytes(1600))
    return base64.b64encode(out.getvalue()).decode("ascii")


def fake_compare(route):
    sample = route.request.url.split("sample=")[1]
    voice = {"audio_b64": silent_wav_b64(), "mime": "audio/wav"}
    route.fulfill(content_type="application/json", body=json.dumps({
        "sample_text": f"Sample line: {sample}",
        "a": {"label": "Bulbul v4 Flash", "ms": 310, **voice},
        "b": {"label": "Sarvam's latest TTS model", "ms": 870, **voice},
    }))


def test_the_rail_names_each_product_between_the_phones(page, base_url):
    page.goto(f"{base_url}/demo/")

    pills = page.locator(".rail [data-product]")

    expect(pills).to_have_count(6)
    for name in ("Saaras", "Sarvam-105B", "Bulbul v3", "Sarvam's latest TTS model", "Prism", "Translate"):
        expect(page.locator(".rail .products")).to_contain_text(name)
    for product in PRODUCTS:
        expect(lit(page, product)).to_have_attribute("data-lit", "false")


def test_pills_light_as_a_live_call_uses_each_product(page, base_url):
    page.goto(f"{base_url}/demo/")
    caller = page.frame_locator("#callerFrame")
    caller.locator("[data-scenario='delivery']").click()

    expect(lit(page, "bulbul")).to_have_attribute("data-lit", "true", timeout=15_000)  # the greeting
    expect(lit(page, "saaras")).to_have_attribute("data-lit", "false")
    for product in ("saaras", "llm", "prism"):
        expect(lit(page, product)).to_have_attribute("data-lit", "true", timeout=30_000)
    expect(lit(page, "translate")).to_have_attribute("data-lit", "false")
    expect(page.locator("#latency")).to_have_text(re.compile(r"Last turn: [\d,]+ ms$"))

    expect(caller.locator(".line-agent span:not(.dots)")).to_have_count(2, timeout=15_000)
    call_id = page.request.get(f"{base_url}/api/calls").json()[0]["call_id"]
    page.request.post(f"{base_url}/api/calls/{call_id}/owner_message", data={"text": "Call back later"})

    expect(lit(page, "translate")).to_have_attribute("data-lit", "true", timeout=30_000)
    # Live replies are Bulbul v3, so a whole call never credits the latest model.
    expect(lit(page, "tts")).to_have_attribute("data-lit", "false")

    page.click("#restart")

    for product in PRODUCTS:
        expect(lit(page, product)).to_have_attribute("data-lit", "false")
    expect(page.locator("#latency")).to_have_text("Last turn: –")


def test_a_message_from_another_window_does_not_light_a_pill(page, base_url):
    page.goto(f"{base_url}/demo/")

    page.evaluate("window.postMessage({source: 'haanji-caller', event: 'upload'}, location.origin)")
    page.wait_for_timeout(300)

    expect(lit(page, "saaras")).to_have_attribute("data-lit", "false")


# 404: the endpoint is not there. 503: the latest model is not configured on the server.
@pytest.mark.parametrize("status", [404, 503])
def test_the_compare_panel_stays_hidden_without_a_comparison(page, base_url, status):
    page.route(COMPARE, lambda route: route.fulfill(status=status, body="unavailable"))

    with page.expect_response(COMPARE):
        page.goto(f"{base_url}/demo/")

    expect(page.locator("#compare")).to_be_hidden()


@pytest.mark.parametrize("status", [404, 503])
def test_the_compare_panel_goes_away_when_a_later_sample_is_unavailable(page, base_url, status):
    def only_the_first(route):
        if route.request.url.endswith("sample=hinglish"):
            fake_compare(route)
        else:
            route.fulfill(status=status, body="unavailable")

    page.route(COMPARE, only_the_first)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#compare")).to_be_visible()

    page.click("[data-sample='telugu']")

    expect(page.locator("#compare")).to_be_hidden()


def test_the_compare_panel_offers_both_voices_for_each_sample(page, base_url):
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    panel = page.locator("#compare")
    expect(panel).to_be_visible()
    panel.locator("summary").click() if not panel.evaluate("node => node.open") else None

    expect(page.locator("#sampleText")).to_have_text("Sample line: hinglish")
    expect(page.locator("#playA")).to_contain_text("Bulbul v4 Flash")
    expect(page.locator("#playA")).to_contain_text("310 ms")
    expect(page.locator("#playB")).to_contain_text("Sarvam's latest TTS model")

    page.click("[data-sample='telugu']")

    expect(page.locator("#sampleText")).to_have_text("Sample line: telugu")
    page.evaluate(
        "() => { HTMLMediaElement.prototype.play = function () {"
        " window.played = this.src.split(',')[0]; return Promise.resolve(); }; }"
    )
    page.click("#playB")
    assert page.evaluate("window.played") == "data:audio/wav;base64"


@pytest.mark.parametrize("width, height", [(900, 620), (1100, 700)])
def test_the_phones_make_room_when_the_compare_panel_appears(page, base_url, width, height):
    page.set_viewport_size({"width": width, "height": height})
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#compare")).to_be_visible()
    page.wait_for_timeout(500)

    rail_top = page.locator(".rail").bounding_box()["y"]

    for device in page.locator(".device").all():
        box = device.bounding_box()
        assert box["y"] + box["height"] <= rail_top + 1, "a phone covers the product rail"


def test_the_call_buttons_stay_on_screen_in_a_small_window_with_the_compare_panel(page, base_url):
    page.set_viewport_size({"width": 900, "height": 620})
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#compare")).to_be_visible()
    page.wait_for_timeout(500)
    caller = page.frame_locator("#callerFrame")

    for selector in ("#callButton", "[data-scenario='kyc']"):
        expect(caller.locator(selector)).to_be_in_viewport(ratio=0.99)

    caller.locator("[data-scenario='kyc']").click()

    for selector in ("#micButton", "#hangupButton"):
        expect(caller.locator(selector)).to_be_in_viewport(ratio=0.99)


def test_mock_mode_does_not_call_the_compare_endpoint(page, base_url):
    calls = []
    page.on("request", lambda request: "tts-compare" in request.url and calls.append(request.url))

    page.goto(f"{base_url}/demo/?mock=1")
    page.wait_for_timeout(1_000)

    assert calls == []
    expect(page.locator("#compare")).to_be_hidden()


def announced(page):
    return page.locator("#announce")


def is_open(page):
    return page.locator("#compare").evaluate("node => node.open")


@pytest.mark.parametrize("width, height, opened", [(1280, 620, False), (1280, 720, False), (1280, 768, True)])
def test_the_compare_panel_opens_by_itself_only_when_there_is_room(page, base_url, width, height, opened):
    page.set_viewport_size({"width": width, "height": height})
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#compare")).to_be_visible()

    assert is_open(page) is opened


def test_a_failed_first_load_says_so_and_can_be_retried(page, base_url):
    answers = [lambda route: route.fulfill(status=500, body="broken"), fake_compare]
    page.route(COMPARE, lambda route: answers.pop(0)(route))
    page.goto(f"{base_url}/demo/")

    expect(page.locator("#compareStatus")).to_be_visible()
    expect(page.locator("#compareStatus")).to_contain_text("Could not load this sample")

    page.click("[data-sample='hinglish']")

    expect(page.locator("#sampleText")).to_have_text("Sample line: hinglish")


def test_a_failed_switch_drops_the_previous_samples_timings(page, base_url):
    def only_the_first(route):
        if route.request.url.endswith("sample=hinglish"):
            fake_compare(route)
        else:
            route.fulfill(status=500, body="broken")

    page.route(COMPARE, only_the_first)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#playA")).to_contain_text("310 ms")

    page.click("[data-sample='telugu']")

    expect(page.locator("#compareStatus")).to_contain_text("Could not load this sample")
    for button, label in (("#playA", "Bulbul v4 Flash"), ("#playB", "Sarvam's latest TTS model")):
        expect(page.locator(button)).to_be_disabled()
        expect(page.locator(button)).to_have_text(f"▶ {label}")


@pytest.mark.parametrize("dismiss", ["escape", "outside", "phone"])
def test_the_floating_compare_panel_can_be_dismissed(page, base_url, dismiss):
    page.set_viewport_size({"width": 1100, "height": 700})
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    page.locator("#compare summary").click()
    expect(page.locator("#playA")).to_be_visible()

    if dismiss == "escape":
        page.keyboard.press("Escape")
    elif dismiss == "outside":
        page.locator(".bar h1").click()
    else:
        page.frame_locator("#callerFrame").locator(".eyebrow, .contact h1").last.click()

    expect(page.locator("#playA")).to_be_hidden()


def test_the_compare_panel_in_its_own_column_stays_open(page, base_url):
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#playA")).to_be_visible()

    page.keyboard.press("Escape")
    page.locator(".bar h1").click()

    expect(page.locator("#playA")).to_be_visible()


def test_the_compare_panel_folds_away_when_the_window_narrows(page, base_url):
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#playA")).to_be_visible()

    page.set_viewport_size({"width": 1100, "height": 700})

    expect(page.locator("#playA")).to_be_hidden()


def test_a_screen_reader_hears_which_products_were_used(page, base_url):
    page.goto(f"{base_url}/demo/")
    expect(announced(page)).to_have_attribute("role", "status")
    expect(announced(page)).to_have_text("")
    caller = page.frame(url=re.compile(r"/caller/"))
    report = "data => parent.postMessage({source: 'haanji-caller', ...data}, location.origin)"

    caller.evaluate(report, {"event": "upload"})
    expect(announced(page)).to_have_text("Used in this call: Saaras")

    caller.evaluate(report, {"event": "live_risk"})
    expect(announced(page)).to_have_text("Used in this call: Saaras, Prism")

    caller.evaluate(report, {"event": "turn", "ms": 3141})
    expect(announced(page)).to_have_text("Last turn: 3,141 ms")

    page.click("#restart")

    expect(announced(page)).to_have_text("")


# Choosing the other voice before the first has started rejects the first play() with AbortError.
@pytest.mark.parametrize("error, message", [
    ("AbortError", ""), ("NotSupportedError", "This browser could not play the sample."),
])
def test_only_a_real_playback_failure_is_reported(page, base_url, error, message):
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#playA")).to_be_enabled()
    page.evaluate(
        "name => { HTMLMediaElement.prototype.play ="
        " function () { return Promise.reject(new DOMException('x', name)); }; }", error
    )

    page.click("#playA")
    page.wait_for_timeout(200)

    expect(page.locator("#compareStatus")).to_have_text(message)


PLAYS = "() => { HTMLMediaElement.prototype.play = function () { return Promise.resolve(); }; }"
# The parent briefing is an audio element on the owner's dashboard, in a .briefing box.
BRIEFING_PLAYS = """() => {
  const box = document.createElement('div');
  box.className = 'briefing';
  const audio = document.createElement('audio');
  box.append(audio);
  document.body.append(box);
  audio.dispatchEvent(new Event('playing'));
}"""


def owner_frame(page):
    page.frame_locator("#ownerFrame").locator("body").wait_for()
    return page.frame(url=re.compile(r"/dashboard/"))


def test_only_the_latest_voice_in_the_comparison_credits_the_latest_model(page, base_url):
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#playA")).to_be_enabled()
    page.evaluate(PLAYS)

    page.click("#playA")
    page.wait_for_timeout(200)
    expect(lit(page, "tts")).to_have_attribute("data-lit", "false")

    page.click("#playB")
    expect(lit(page, "tts")).to_have_attribute("data-lit", "true")


def test_playing_the_parent_briefing_credits_the_latest_model(page, base_url):
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#playB")).to_be_enabled()

    owner_frame(page).evaluate(BRIEFING_PLAYS)

    expect(lit(page, "tts")).to_have_attribute("data-lit", "true")


def test_a_briefing_is_not_credited_when_the_latest_model_is_not_configured(page, base_url):
    page.route(COMPARE, lambda route: route.fulfill(status=503, body="not configured"))
    with page.expect_response(COMPARE):
        page.goto(f"{base_url}/demo/")

    owner_frame(page).evaluate(BRIEFING_PLAYS)
    page.wait_for_timeout(200)

    expect(lit(page, "tts")).to_have_attribute("data-lit", "false")


# The column scrolls without showing it, so anything past its foot, like the credit note, is missed.
@pytest.mark.parametrize("width, height", [(1200, 720), (1280, 720), (1200, 768), (1280, 768), (1920, 1080)])
def test_the_rail_fits_its_column_before_and_after_a_call(page, base_url, width, height):
    page.set_viewport_size({"width": width, "height": height})
    page.route(COMPARE, fake_compare)
    page.goto(f"{base_url}/demo/")
    expect(page.locator("#compare")).to_be_visible()
    hidden = "() => { const rail = document.querySelector('.rail'); return rail.scrollHeight - rail.clientHeight; }"
    assert page.evaluate(hidden) <= 0, "on load"

    caller = page.frame(url=re.compile(r"/caller/"))
    report = "data => parent.postMessage({source: 'haanji-caller', ...data}, location.origin)"
    for event in ("upload", "reply", "playback", "live_risk", "owner_relayed"):
        caller.evaluate(report, {"event": event})
    caller.evaluate(report, {"event": "turn", "ms": 3141})
    expect(lit(page, "translate")).to_have_attribute("data-lit", "true")

    assert page.evaluate(hidden) <= 0, "with the pills lit"
