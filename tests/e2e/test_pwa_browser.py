"""Kavalis as an installed app: the service worker takes over and never stores a call.

Run: E2E=1 pytest tests/e2e
"""
import os

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

from tests.e2e.test_demo_fakes import base_url, browser, page, spy  # noqa: E402,F401

STORED = """async () => {
  const names = await caches.keys();
  const paths = [];
  for (const name of names) {
    for (const request of await (await caches.open(name)).keys()) paths.push(new URL(request.url).pathname);
  }
  return {names, paths};
}"""


def open_controlled(page, url):
    page.goto(url)
    page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=30_000)


def test_the_worker_stores_the_offline_page_and_nothing_from_the_api(page, base_url):
    open_controlled(page, f"{base_url}/dashboard/")
    page.reload()  # from here on the worker sees every request
    page.evaluate("""async () => {
      const call = await (await fetch('/api/calls', {method: 'POST'})).json();
      await (await fetch('/api/calls/' + call.call_id)).text();
      await (await fetch('/api/calls')).text();
      await (await fetch('/caller/clips/kyc-1.wav')).blob();
    }""")

    assert page.evaluate(STORED) == {"names": ["kavalis-v1"], "paths": ["/offline.html"]}


def test_caches_of_older_versions_are_removed(page, base_url):
    page.goto(f"{base_url}/offline.html")  # no pwa.js here, so no worker yet
    page.evaluate("caches.open('kavalis-v0')")

    open_controlled(page, f"{base_url}/")

    assert page.evaluate(STORED)["names"] == ["kavalis-v1"]


def test_without_a_network_a_page_says_so(page, base_url):
    open_controlled(page, f"{base_url}/dashboard/")
    page.context.set_offline(True)

    page.reload()

    playwright_api.expect(page.get_by_role("heading", name="You're offline")).to_be_visible()
