"""Layout promises from the visual polish (RIS-33), in a real browser. Run: E2E=1 pytest tests/e2e"""
import os

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from tests.e2e.test_demo_fakes import base_url, browser, page, spy  # noqa: E402,F401

expect = playwright_api.expect

PAGES = ["/", "/caller/", "/dashboard/?mock=1", "/demo/?mock=1", "/shield/", "/offline.html"]

# Visible text that runs past either edge of the window. Overflow hidden on the body would hide a
# scrollbar, so this looks at each element with its own text, not only at the page's scroll width.
OFF_SCREEN_TEXT = """() => [...document.querySelectorAll('body *')]
    .filter((node) => node.checkVisibility() && [...node.childNodes]
        .some((child) => child.nodeType === 3 && child.textContent.trim()))
    .filter((node) => { const box = node.getBoundingClientRect();
        return box.width > 1 && (box.left < -1 || box.right > innerWidth + 1); })
    .map((node) => `${node.tagName}.${node.className} "${node.textContent.trim().slice(0, 30)}"`)"""


@pytest.mark.parametrize("path", PAGES)
def test_nothing_runs_off_a_360_pixel_phone(page, base_url, path):
    page.set_viewport_size({"width": 360, "height": 740})
    page.goto(f"{base_url}{path}")
    page.wait_for_timeout(1_500)  # the mock call has started talking

    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.evaluate(OFF_SCREEN_TEXT) == []


@pytest.mark.parametrize("path", ["/", "/shield/", "/offline.html"])
def test_nothing_runs_off_a_360_pixel_phone_with_text_at_200_percent(page, base_url, path):
    page.set_viewport_size({"width": 360, "height": 740})
    page.goto(f"{base_url}{path}")
    page.add_style_tag(content="html { font-size: 200% }")

    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.evaluate(OFF_SCREEN_TEXT) == []


# The caller frame in the demo is only about 390 pixels tall in this window.
def test_the_callers_subtitle_is_whole_under_the_reply_in_a_900_by_620_window(page, base_url):
    page.set_viewport_size({"width": 900, "height": 620})
    page.goto(f"{base_url}/demo/?mock=1")
    caller = page.frame_locator("#callerFrame")
    replies = caller.locator("#transcript .line-agent span:not(.dots)")

    expect(replies).to_have_count(2, timeout=30_000)

    frame = page.frame(url=lambda url: "/caller/" in url)
    frame.wait_for_function("""() => {
        const box = document.getElementById('transcript').getBoundingClientRect();
        const line = [...document.querySelectorAll('#transcript .line-caller')].at(-1).getBoundingClientRect();
        return line.top >= box.top - 1 && line.bottom <= box.bottom + 1;
    }""", timeout=5_000)
    expect(caller.locator("#transcript .line").last).to_be_in_viewport(ratio=0.99)
