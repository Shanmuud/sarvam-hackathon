"""A visitor who hits a call cap is told why, not that Kavalis could not be reached."""
import json

from tests.e2e.test_call_flow import TIMEOUT_MS, base_url, expect, page, spy  # noqa: F401  (fixtures)

LIMIT = "You have made all the calls allowed in an hour. Please try again later, or add ?mock=1 to the page address."


def refuse_calls(page, status, body):
    page.route("**/api/calls", lambda route: route.fulfill(
        status=status, content_type="application/json", body=json.dumps(body)))


def test_a_refused_call_says_why(page, base_url):
    refuse_calls(page, 429, {"detail": LIMIT})
    page.goto(f"{base_url}/caller/")
    page.click("#callButton")
    expect(page.locator("#startNotice")).to_have_text(LIMIT, timeout=TIMEOUT_MS)


def test_other_failures_never_show_what_the_server_said(page, base_url):
    refuse_calls(page, 502, {"detail": "upstream said something private"})
    page.goto(f"{base_url}/caller/")
    page.click("#callButton")
    expect(page.locator("#startNotice")).to_have_text("Could not reach Kavalis. Please try again.", timeout=TIMEOUT_MS)
