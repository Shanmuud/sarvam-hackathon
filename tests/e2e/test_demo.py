"""The /demo/ page in a real browser, in mock mode. Run: E2E=1 pytest tests/e2e/test_demo.py

No Sarvam call is made: live mode is loaded but Call is never pressed, and the wrapper is stubbed.
"""
import base64
import os
import socket
import threading
import time

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

import uvicorn  # noqa: E402

from server import sarvam  # noqa: E402
from server.app import create_app  # noqa: E402

expect = playwright_api.expect


@pytest.fixture(scope="module")
def base_url(tmp_path_factory):
    def no_sarvam(*args, **kwargs):
        raise AssertionError("the demo tests must not call Sarvam")

    patch = pytest.MonkeyPatch()
    for name in ("stt", "chat", "tts"):
        patch.setattr(sarvam, name, no_sarvam)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        create_app(data_dir=tmp_path_factory.mktemp("data")), port=port, log_level="warning",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
    patch.undo()


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except playwright_api.Error:
            browser = p.chromium.launch(channel="chrome")
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    page = browser.new_page(viewport={"width": 1920, "height": 1080})
    errors = []
    page.on("console", lambda message: (
        message.type == "error"
        # The compare panel probes an endpoint that may not exist; the browser logs that 404 itself.
        and "tts-compare" not in message.location.get("url", "")
        and errors.append(message.text)
    ))
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page
    page.close()
    assert errors == []


def phone(page):
    return page.frame_locator("#callerFrame").locator(".phone")


def open_mock_demo_while_the_caller_holds_the_mic(page, base_url):
    """The page's clock only moves when the test moves it, so the mock's short hold cannot run out
    between seeing it and acting on it."""
    page.clock.install()
    page.clock.pause_at(time.time() + 1)
    page.goto(f"{base_url}/demo/?mock=1")
    deadline = time.monotonic() + 30
    while phone(page).get_attribute("data-state") != "recording":
        assert time.monotonic() < deadline, "the mock caller never held the mic"
        page.clock.run_for(100)
    # Old enough to be sent if it were released: under 300 ms any release looks like "ready".
    page.clock.run_for(500)
    expect(phone(page)).to_have_attribute("data-state", "recording", timeout=100)


def test_the_mock_switch_adds_mock_to_both_frames_and_the_address(page, base_url):
    page.goto(f"{base_url}/demo/")
    caller, owner = page.locator("#callerFrame"), page.locator("#ownerFrame")

    page.click("#mockSwitch")

    expect(page).to_have_url(f"{base_url}/demo/?mock=1")
    for frame, path in ((caller, "/caller/"), (owner, "/dashboard/")):
        handle = frame.element_handle().content_frame()
        handle.wait_for_url(f"{base_url}{path}?mock=1")

    page.click("#mockSwitch")

    expect(page).to_have_url(f"{base_url}/demo/")
    for frame, path in ((caller, "/caller/"), (owner, "/dashboard/")):
        frame.element_handle().content_frame().wait_for_url(f"{base_url}{path}")


def test_restart_places_the_mock_call_again(page, base_url):
    page.goto(f"{base_url}/demo/?mock=1")
    agent_lines = page.frame_locator("#callerFrame").locator(".line-agent")
    expect(agent_lines).to_have_count(1, timeout=15_000)

    page.click("#restart")

    expect(agent_lines).to_have_count(0)
    expect(agent_lines).to_have_count(1, timeout=15_000)


def test_taking_over_while_the_mock_holds_the_mic_releases_it(page, base_url):
    open_mock_demo_while_the_caller_holds_the_mic(page, base_url)

    page.frame_locator("#callerFrame").locator(".call-header").click()

    expect(phone(page)).to_have_attribute("data-state", "ready", timeout=1_000)
    expect(page.locator("#note")).to_contain_text("You are the caller now")


def test_taking_over_by_pressing_the_mic_keeps_the_recording(page, base_url):
    open_mock_demo_while_the_caller_holds_the_mic(page, base_url)

    page.frame_locator("#callerFrame").locator("#micButton").hover()
    page.mouse.down()
    page.clock.run_for(2_000)  # Longer than the mock caller's own hold.
    expect(phone(page)).to_have_attribute("data-state", "recording", timeout=100)
    page.mouse.up()

    expect(phone(page)).to_have_attribute("data-state", "thinking", timeout=1_000)


def test_the_mock_call_leaves_keyboard_focus_on_the_demo_controls(page, base_url):
    page.goto(f"{base_url}/demo/")
    page.focus("#mockSwitch")

    page.keyboard.press("Enter")
    expect(phone(page)).to_have_attribute("data-state", "speaking", timeout=15_000)

    expect(page.locator("#mockSwitch")).to_be_focused()


def test_right_clicking_the_mic_does_not_leave_the_mock_hold_recording(page, base_url):
    open_mock_demo_while_the_caller_holds_the_mic(page, base_url)

    page.frame_locator("#callerFrame").locator("#micButton").click(button="right")

    expect(phone(page)).to_have_attribute("data-state", "ready", timeout=1_000)


def test_the_mock_call_is_captions_only_with_no_fake_voice(page, base_url):
    page.add_init_script("""
        window.played = [];
        const play = HTMLMediaElement.prototype.play;
        HTMLMediaElement.prototype.play = function () { window.played.push(this.src); return play.call(this); };
    """)
    page.goto(f"{base_url}/demo/?mock=1")
    # The second agent line is on screen, so the greeting has had its turn to be heard.
    expect(page.frame_locator("#callerFrame").locator(".line-agent")).to_have_count(2, timeout=30_000)

    played = page.locator("#callerFrame").element_handle().content_frame().evaluate("window.played")
    for source in played:
        assert not any(base64.b64decode(source.split(",", 1)[1])[44:]), "the mock played a sound"
    expect(page.locator("[data-product='bulbul']")).to_have_attribute("data-lit", "true")


@pytest.mark.parametrize("width, height", [(915, 412), (1280, 430), (900, 500), (900, 560), (1280, 560)])
def test_hang_up_can_be_reached_in_a_short_window(page, base_url, width, height):
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{base_url}/demo/?mock=1")
    hang_up = page.frame_locator("#callerFrame").locator("#hangupButton")
    expect(hang_up).to_be_visible(timeout=15_000)

    box = hang_up.bounding_box()
    page.mouse.move(2, height / 2)  # Over the page itself, not a frame, as a user would scroll it.
    page.mouse.wheel(0, max(0, box["y"] + box["height"] - height + 8))

    expect(hang_up).to_be_in_viewport(ratio=0.99)  # A scaled frame rounds to 0.9999.


@pytest.mark.parametrize("width, height", [(900, 620), (1280, 720), (1366, 650), (1920, 1080)])
def test_side_by_side_phones_stay_readable_with_the_call_buttons_on_screen(page, base_url, width, height):
    page.set_viewport_size({"width": width, "height": height})
    page.goto(f"{base_url}/demo/?mock=1")
    caller = page.frame_locator("#callerFrame")
    expect(caller.locator("#hangupButton")).to_be_visible(timeout=15_000)

    for device in page.locator(".device").all():
        assert float(device.evaluate("node => node.style.getPropertyValue('--scale')")) >= 0.85
    for button in ("#micButton", "#hangupButton"):
        expect(caller.locator(button)).to_be_in_viewport(ratio=0.99)
