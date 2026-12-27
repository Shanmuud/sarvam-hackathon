"""The family's view of a call, in a real browser. Run: E2E=1 pytest tests/e2e/test_dashboard_family.py

The server is faked as in test_dashboard_guardian.py. Calls have fixed old dates.
"""
import os

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

from tests.e2e.test_dashboard_guardian import (  # noqa: E402,F401
    EVERYTHING, browser, expect, height_of, make_call, open_dashboard, open_history, page, serve,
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

# ---------- the scam-stage ladder ----------

def lit(card):
    return card.locator(".ladder li[data-lit='true'] .stage")


def with_risk(call: dict, reason: str, scam: float = 0.9, **signals) -> dict:
    call["live_risk"] = {"genuine": 1 - scam, "spam": 0.0, "scam": scam, "reason": reason}
    if signals:
        call["live_risk"]["signals"] = signals
    return call


ASK = "Ask (OTP / money / app)"


def test_the_ladder_lights_from_the_flags_and_keeps_what_it_has_seen(page, serve):
    backend, base_url = serve()
    call = with_risk(make_call(status="live", verdict=None), "asked for OTP, PIN or password")
    backend.put(call)
    open_dashboard(page, base_url)
    card = page.locator("#live .live-card")

    expect(card.locator(".ladder .stage")).to_have_text(["Contact", "Pretext", "Pressure", ASK, "Hang-up"])
    expect(lit(card)).to_have_text(["Contact", "Pretext", ASK])
    ask = card.locator(".ladder li[data-stage='ask']")
    expect(ask).to_contain_text("OTP or PIN")
    expect(ask).to_contain_text("seen")
    expect(card.locator(".ladder li[data-stage='pressure']")).to_contain_text("not seen")

    backend.push(with_risk(call, "threatens or rushes"))

    expect(lit(card)).to_have_text(["Contact", "Pretext", "Pressure", ASK])


def test_a_quiet_call_has_only_contact_lit(page, serve):
    backend, base_url = serve()
    backend.put(with_risk(make_call(status="live", verdict=None), "no warning signs", scam=0.05))
    open_dashboard(page, base_url)

    expect(lit(page.locator("#live .live-card"))).to_have_text(["Contact"])


def test_signals_light_stages_and_junk_is_ignored(page, serve):
    backend, base_url = serve()
    backend.put(with_risk(make_call(status="live", verdict=None), "", scam=0.1,
                          pressure={"choice": "yes"}, ask={"choice": "no"}, pretext="junk", other=None))
    open_dashboard(page, base_url)

    expect(lit(page.locator("#live .live-card"))).to_have_text(["Contact", "Pressure"])


def test_a_finished_scam_shows_how_far_it_went(page, serve):
    backend, base_url = serve()
    backend.put(with_risk(make_call(ended_by="owner"), "asked for OTP, PIN or password"))
    open_dashboard(page, base_url)

    item = open_history(page)

    expect(lit(item)).to_have_text(["Contact", "Pretext", ASK, "Hang-up"])
    expect(item.locator(".ladder li[data-stage='hangup']")).to_contain_text("you ended it")


def test_a_call_with_no_scam_signals_has_no_ladder_once_it_ends(page, serve):
    backend, base_url = serve()
    backend.put(with_risk(make_call(verdict="genuine"), "delivery OTP: check the shop and item", scam=0.45))
    open_dashboard(page, base_url)

    ladder = open_history(page).locator(".ladder")

    expect(ladder).to_have_count(1)
    expect(ladder).to_be_hidden()

# ---------- Voice Lab ----------

VOICES = (*EVERYTHING, "voicelab")


def test_voice_lab_plays_the_same_line_in_two_voices(page, serve):
    backend, base_url = serve(features=VOICES)
    open_dashboard(page, base_url)
    lab = page.locator("#voicelab")

    expect(lab).to_be_visible()
    expect(lab.locator("#voicelab-text")).to_have_text("Aapka parcel aa gaya hai.")
    expect(lab.get_by_role("button")).to_have_text(["▶ A · Bulbul v4 Flash", "▶ B · Sarvam's latest TTS model"])
    assert "ms" not in lab.inner_text().split()  # no timings
    assert "987" not in lab.inner_text()
    for button in lab.get_by_role("button").all():
        assert height_of(button) >= 48

    b = lab.get_by_role("button").nth(1)
    b.click()

    expect(b).to_have_attribute("aria-pressed", "true")


@pytest.mark.parametrize("status", [503, 502])
def test_voice_lab_stays_hidden_when_there_is_nothing_to_compare(page, serve, status):
    backend, base_url = serve(features=VOICES)
    backend.failing["voicelab"] = status

    with page.expect_response("**/api/demo/tts-compare*"):
        open_dashboard(page, base_url)

    expect(page.locator("#voicelab")).to_have_count(1)
    expect(page.locator("#voicelab")).to_be_hidden()


def test_voice_lab_is_not_asked_for_where_the_server_lacks_it(page, serve):
    backend, base_url = serve()
    open_dashboard(page, base_url)

    expect(page.locator("#voicelab")).to_be_hidden()
    assert not [r for r in backend.requests if r["path"].endswith("tts-compare")]


def test_voice_lab_is_left_out_when_the_dashboard_is_inside_another_page(page, serve):
    # The demo page shows the dashboard in a frame and has its own Compare voices panel.
    backend, base_url = serve(features=VOICES)
    page.route(f"{base_url}/frame", lambda route: route.fulfill(
        content_type="text/html", body='<iframe src="/dashboard/" width="390" height="800"></iframe>'))

    page.goto(f"{base_url}/frame")
    inner = page.frame_locator("iframe")
    expect(inner.locator("#status")).to_have_text("On duty")
    page.wait_for_timeout(500)

    expect(inner.locator("#voicelab")).to_be_hidden()
    assert not [r for r in backend.requests if r["path"].endswith("tts-compare")]
