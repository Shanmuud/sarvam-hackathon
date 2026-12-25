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

PRODUCTS = ("saaras", "llm", "tts", "prism", "translate")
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


def test_the_rail_names_the_five_products_between_the_phones(page, base_url):
    page.goto(f"{base_url}/demo/")

    pills = page.locator(".rail [data-product]")

    expect(pills).to_have_count(5)
    for name in ("Saaras", "Sarvam-105B", "Sarvam's latest TTS model", "Prism", "Translate"):
        expect(page.locator(".rail .products")).to_contain_text(name)
    for product in PRODUCTS:
        expect(lit(page, product)).to_have_attribute("data-lit", "false")


def test_pills_light_as_a_live_call_uses_each_product(page, base_url):
    page.goto(f"{base_url}/demo/")
    caller = page.frame_locator("#callerFrame")
    caller.locator("[data-scenario='delivery']").click()

    expect(lit(page, "tts")).to_have_attribute("data-lit", "true", timeout=15_000)  # the greeting
    expect(lit(page, "saaras")).to_have_attribute("data-lit", "false")
    for product in ("saaras", "llm", "prism"):
        expect(lit(page, product)).to_have_attribute("data-lit", "true", timeout=30_000)
    expect(lit(page, "translate")).to_have_attribute("data-lit", "false")
    expect(page.locator("#latency")).to_have_text(re.compile(r"Last turn: [\d,]+ ms$"))

    expect(caller.locator(".line-agent span:not(.dots)")).to_have_count(2, timeout=15_000)
    call_id = page.request.get(f"{base_url}/api/calls").json()[0]["call_id"]
    page.request.post(f"{base_url}/api/calls/{call_id}/owner_message", data={"text": "Call back later"})

    expect(lit(page, "translate")).to_have_attribute("data-lit", "true", timeout=30_000)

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
