"""The family's view of a call, in a real browser. Run: E2E=1 pytest tests/e2e/test_dashboard_family.py

The server is faked as in test_dashboard_guardian.py. Calls have fixed old dates.
"""
import os

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

from tests.e2e.test_dashboard_guardian import (  # noqa: E402,F401
    browser, expect, height_of, make_call, open_dashboard, open_history, page, serve,
)

# ---------- Suniye first ----------


def top_of(locator) -> float:
    return locator.bounding_box()["y"]


def test_suniye_is_the_first_action_on_a_family_card(page, serve):
    backend, base_url = serve()
    backend.put(make_call(caller_number="+91 98765 43210"))
    open_dashboard(page, base_url)

    item = open_history(page)

    first = item.locator(".panel").locator("button:visible, a:visible, input:visible").first
    expect(first).to_have_class("listen")
    listen = item.locator(".listen")
    assert height_of(listen) >= 48
    for later in (item.get_by_role("link", name="Call back"), item.locator(".btn-block"),
                  item.locator(".langs")):
        assert top_of(listen) < top_of(later)


def test_one_tap_speaks_in_the_language_of_the_call(page, serve):
    backend, base_url = serve()
    backend.put(make_call(language="te-IN"))
    open_dashboard(page, base_url)
    item = open_history(page)

    item.locator(".listen").click()

    expect(item.locator(".briefing-text")).to_have_text("Briefing in te-IN")


def test_the_button_shows_that_the_briefing_is_loading(page, serve):
    backend, base_url = serve()
    backend.delays["briefing"] = 1.5
    backend.put(make_call())
    open_dashboard(page, base_url)
    item = open_history(page)
    listen = item.locator(".listen")

    listen.click()

    expect(listen).to_have_attribute("aria-disabled", "true")
    expect(item.locator(".briefing-status")).to_contain_text("Getting it ready")
    expect(item.locator(".briefing-text")).to_be_visible()
    expect(listen).not_to_have_attribute("aria-disabled", "true")


def test_a_failed_briefing_can_be_tried_again(page, serve):
    backend, base_url = serve()
    backend.failing["briefing"] = 502
    backend.put(make_call())
    open_dashboard(page, base_url)
    item = open_history(page)
    listen = item.locator(".listen")

    listen.click()
    expect(item.locator(".briefing-status")).to_contain_text("Could not get the briefing")
    expect(listen).to_contain_text("Try again")

    del backend.failing["briefing"]
    listen.click()

    expect(item.locator(".briefing-text")).to_have_text("Briefing in hi-IN")
    expect(item.locator(".briefing-status")).to_have_text("")
    expect(listen).to_contain_text("Listen for Amma / Papa")

# ---------- 1930 or Chakshu ----------

def test_a_scam_offers_1930_or_chakshu_with_when_to_use_each(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    open_dashboard(page, base_url)

    evidence = open_history(page).locator(".evidence")

    money, nothing = evidence.locator(".choice").nth(0), evidence.locator(".choice").nth(1)
    expect(money.get_by_role("link", name="Money already sent? Call 1930 now")).to_have_attribute("href", "tel:1930")
    expect(money.get_by_role("link", name="cybercrime.gov.in")).to_have_attribute("href", "https://cybercrime.gov.in/")
    expect(money.locator("p")).to_contain_text("money has left")
    expect(nothing.get_by_role("link", name="Nothing lost? Report the number on Chakshu")).to_have_attribute(
        "href", "https://sancharsaathi.gov.in/sfc/")
    expect(nothing.locator("p")).to_contain_text("no money")
    for link in evidence.locator("a").all():
        assert height_of(link) >= 48
        if link.get_attribute("href").startswith("https:"):
            assert link.get_attribute("target") == "_blank"
            assert "noopener" in link.get_attribute("rel")

# ---------- You typed → They heard ----------

def said(role: str, text: str, **extra) -> dict:
    return {"role": role, "text": text, "ts": "2026-12-26T09:30:10.000Z", **extra}


def test_what_you_typed_is_shown_beside_what_the_caller_heard(page, serve):
    backend, base_url = serve()
    call = make_call()
    call["transcript"] += [
        said("owner", "Leave it with the guard"), said("owner", "Thank you"),
        said("agent", "गार्ड के पास रख दीजिए। धन्यवाद।"),
    ]
    backend.put(call)
    open_dashboard(page, base_url)

    relay = open_history(page).locator(".relay")

    expect(relay.locator(".typed")).to_have_text(["Leave it with the guard", "Thank you"])
    expect(relay.locator(".heard")).to_have_text(["गार्ड के पास रख दीजिए। धन्यवाद।"])
    expect(relay.locator(".heard")).to_have_attribute("lang", "hi")
    expect(relay.locator(".lang-chip")).to_have_text("Hindi")
    expect(relay).to_contain_text("You typed")
    expect(relay).to_contain_text("They heard")


def test_a_call_with_no_messages_has_no_you_typed_block(page, serve):
    backend, base_url = serve()
    backend.put(make_call("live", status="live", verdict=None))
    backend.put(make_call())
    open_dashboard(page, base_url)
    item = open_history(page)

    for relay in (page.locator("#live .relay"), item.locator(".relay")):
        expect(relay).to_have_count(1)
        expect(relay).to_be_hidden()


def test_a_message_that_was_not_delivered_is_not_shown_as_heard(page, serve):
    backend, base_url = serve()
    call = make_call()
    call["transcript"] += [said("owner", "Never spoken", failed=True), said("agent", "ठीक है।")]
    backend.put(call)
    open_dashboard(page, base_url)

    expect(open_history(page).locator(".relay")).to_be_hidden()


def test_the_pair_appears_on_the_live_card_once_the_caller_hears_it(page, serve):
    backend, base_url = serve()
    call = make_call(status="live", verdict=None, language="te-IN")
    backend.put(call)
    open_dashboard(page, base_url)
    relay = page.locator("#live .relay")
    expect(relay).to_be_hidden()

    call["transcript"] += [said("owner", "Call back in 1 hour"), said("agent", "ఒక గంట తర్వాత కాల్ చేయండి.")]
    backend.push(call)

    expect(relay.locator(".typed")).to_have_text(["Call back in 1 hour"])
    expect(relay.locator(".heard")).to_have_text(["ఒక గంట తర్వాత కాల్ చేయండి."])
    expect(relay.locator(".lang-chip")).to_have_text("Telugu")
