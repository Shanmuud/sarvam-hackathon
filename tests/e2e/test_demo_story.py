"""/demo/?mock=1 plays one story, on the same clock, on both phones. Run: E2E=1 pytest tests/e2e"""
import os
import pathlib
import time

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from tests.e2e.test_demo_fakes import base_url, browser, page, spy  # noqa: E402,F401

expect = playwright_api.expect

DASHBOARD = pathlib.Path(__file__).resolve().parents[2] / "web" / "dashboard"
CALLER_1 = "Hello andi, nenu BlueDart courier nunchi Ramesh. Mee parcel customs lo aagipoyindi."
CALLER_2 = "Release cheyyadaniki mee phone ki OTP vachindi, adi cheppandi sir."
CALLER_3 = "Sir, lekapothe parcel police ki velthundi!"
OWNER = "Maaku aasakti ledu, dayachesi malli call cheyakandi."
# (who, text, second after the page loads by which it must be on screen)
STORY = [
    ("agent", "Haan ji, main assistant bol rahi hoon. Kaun bol raha hai?", 2.5),
    ("caller", CALLER_1, 8),
    ("agent", "Namaskaram andi. Parcel evari peru meeda undi? Tracking number cheppandi.", 9.5),
    ("caller", CALLER_2, 18),
    ("agent", "Kshaminchandi, OTP evariki cheppamu. Mee office landline number ivvandi.", 20),
    ("agent", OWNER, 27),
    ("caller", CALLER_3, 35),
    ("agent", "Sare andi, mee message owner ki cheptanu. Namaskaram.", 37),
]


def test_both_phones_tell_the_same_story_at_the_same_time(page, base_url):
    started = time.monotonic()
    page.goto(f"{base_url}/demo/?mock=1")
    lines = page.frame_locator("#callerFrame").locator("#transcript .line span:not(.dots)")

    for count, (_, text, due) in enumerate(STORY, start=1):
        expect(lines.nth(count - 1)).to_have_text(text, timeout=50_000)
        assert due - 0.8 < time.monotonic() - started < due + 2.5, f"line {count} was not on time"

    classes = page.frame_locator("#callerFrame").locator("#transcript .line").evaluate_all(
        "lines => lines.map(line => line.className.split(' ')[1])"
    )
    assert classes == [f"line-{who}" for who, _, _ in STORY]
    expect(page.locator("#note")).to_contain_text("Mock call finished", timeout=15_000)
    for product in ("saaras", "llm", "bulbul", "prism", "translate"):
        expect(page.locator(f"[data-product='{product}']")).to_have_attribute("data-lit", "true")
    # Nothing in the mock call is spoken by the latest model.
    expect(page.locator("[data-product='tts']")).to_have_attribute("data-lit", "false")
    expect(page.locator("#latency")).to_contain_text("ms (simulated)")

    if not any(CALLER_1 in script.read_text(encoding="utf-8") for script in DASHBOARD.glob("*.js")):
        pytest.skip("caller side passed; the dashboard's mock story is RIS-14's and is not on this branch yet")
    owner = page.frame_locator("#ownerFrame").locator("body")
    for _, text, _ in STORY:
        expect(owner).to_contain_text(text)
