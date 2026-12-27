"""The owner dashboard in a real browser. Run: E2E=1 pytest tests/e2e/test_dashboard_guardian.py

The endpoints of RIS-12 (events, hangup, summary retry) and RIS-13 (briefing) are faked here, in front of
the real app, so these tests say what the dashboard expects of them. No Sarvam call is made.
"""
import base64
import copy
import datetime
import json
import os
import pathlib
import queue
import re
import threading
import time

import pytest

if os.environ.get("E2E") != "1":
    pytest.skip("browser test: set E2E=1 to run it", allow_module_level=True)

playwright_api = pytest.importorskip("playwright.sync_api", reason="Playwright is not installed")

import uvicorn  # noqa: E402
from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402
from fastapi.responses import JSONResponse

from server import sarvam  # noqa: E402
from server.app import create_app  # noqa: E402

expect = playwright_api.expect

EVERYTHING = ("events", "hangup", "retry", "briefing")
SMALL_PHONE = {"width": 375, "height": 667}
SILENCE = base64.b64encode(b"RIFF$\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
                           b"\x40\x1f\x00\x00\x40\x1f\x00\x00\x01\x00\x08\x00data\x00\x00\x00\x00").decode()


def make_call(call_id="c1", status="ended", scam=0.9, verdict="scam", **extra):
    summary = None
    if verdict:
        summary = {
            "who": "Caller posing as a bank", "what": "Asked for an OTP", "verdict": verdict,
            "confidence": {"genuine": 0.02, "spam": 0.03, "scam": 0.95}, "two_line": "A fake bank call.",
        }
    call = {
        "call_id": call_id, "started_at": "2026-12-26T09:30:00.000Z", "status": status, "language": "hi-IN",
        "transcript": [
            {"role": "agent", "text": "Haan ji, kaun bol raha hai?", "ts": "2026-12-26T09:30:00.000Z"},
            {"role": "caller", "text": "Apna OTP batao.", "ts": "2026-12-26T09:30:05.000Z"},
        ],
        "live_risk": {"genuine": 1 - scam, "spam": 0.0, "scam": scam, "reason": "asked for OTP"},
        "pending_owner_messages": [], "summary": summary,
        "summary_status": "ready" if verdict else "pending", "ended_by": None,
    }
    call.update(extra)
    return call


class Backend:
    """What the dashboard talks to: the calls it is served and every request it made."""

    def __init__(self):
        self.calls: list[dict] = []
        self.token: str | None = None  # set it to refuse every other owner token
        self.requests: list[dict] = []
        self.streams: list[queue.Queue] = []
        self.gone: set[str] = set()  # features that are routed but answer 404
        self.forgotten: set[str] = set()  # features answering for a call the server no longer has
        self.failing: dict[str, int] = {}  # feature -> status to answer with
        self.delays: dict[str, float] = {}  # feature -> seconds before answering
        self.closing = threading.Event()

    def check(self, feature: str) -> None:
        if feature in self.gone:
            raise HTTPException(404, "Not Found")
        if feature in self.forgotten:
            raise HTTPException(404, "No such call")
        if feature in self.failing:
            raise HTTPException(self.failing[feature], "nope")

    def find(self, call_id: str) -> dict:
        return next(c for c in self.calls if c["call_id"] == call_id)

    def put(self, call: dict) -> None:
        others = [c for c in self.calls if c["call_id"] != call["call_id"]]
        self.calls = [call, *others]

    def push(self, call: dict) -> None:
        """Change a call and tell every open event stream."""
        self.put(call)
        for stream in list(self.streams):
            stream.put(copy.deepcopy(call))

    def posts(self, suffix: str) -> list[dict]:
        return [r for r in self.requests if r["method"] == "POST" and r["path"].endswith(suffix)]


def build_app(backend: Backend, data_dir, features) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def record(request: Request, call_next):
        backend.requests.append({
            "method": request.method, "path": request.url.path, "query": dict(request.query_params),
            "token": request.headers.get("x-owner-token"),
        })
        if backend.token and request.url.path.startswith("/api/"):
            given = request.headers.get("x-owner-token") or request.query_params.get("token")
            if given != backend.token:
                return JSONResponse({"detail": "Owner token required"}, status_code=401)
        return await call_next(request)

    @app.get("/api/calls")
    def calls():
        backend.check("calls")
        return backend.calls

    @app.post("/api/calls/{call_id}/owner_message")
    def owner_message(call_id: str, body: dict):
        time.sleep(0.3)  # long enough to see the controls while a message is being sent
        backend.check("owner_message")
        call = backend.find(call_id)
        call["pending_owner_messages"].append({"text": body["text"]})
        return call

    if "events" in features:
        @app.get("/api/events")
        def events():
            backend.check("events")
            stream = queue.Queue()
            backend.streams.append(stream)

            def lines():
                yield ": hello\n\n"
                while not backend.closing.is_set():
                    try:
                        call = stream.get(timeout=0.1)
                    except queue.Empty:
                        yield ": ping\n\n"
                        continue
                    yield f"event: call\ndata: {json.dumps(call)}\n\n"

            return StreamingResponse(lines(), media_type="text/event-stream")

    if "hangup" in features:
        @app.post("/api/calls/{call_id}/hangup")
        def hangup(call_id: str):
            time.sleep(backend.delays.get("hangup", 0))
            backend.check("hangup")
            return backend.find(call_id)

    if "retry" in features:
        @app.post("/api/calls/{call_id}/summary/retry")
        def retry(call_id: str):
            time.sleep(backend.delays.get("retry", 0))
            backend.check("retry")
            call = backend.find(call_id)
            call.update(make_call(call_id))
            return call

    if "briefing" in features:
        @app.post("/api/calls/{call_id}/briefing")
        def briefing(call_id: str, body: dict):
            time.sleep(backend.delays.get("briefing", 0))
            backend.check("briefing")
            return {"text": f"Briefing in {body['language']}", "audio_b64": SILENCE,
                    "mime": "audio/wav", "language": body["language"]}

    if "voicelab" in features:
        @app.get("/api/demo/tts-compare")
        def tts_compare(sample: str):
            backend.check("voicelab")
            side = {"audio_b64": SILENCE, "mime": "audio/wav", "ms": 987}
            return {"sample_text": "Aapka parcel aa gaya hai.",
                    "a": {"label": "Bulbul v4 Flash", **side},
                    "b": {"label": "Sarvam's latest TTS model", **side}}

    app.mount("/", create_app(data_dir=data_dir))  # the real dashboard files
    return app


@pytest.fixture
def serve(tmp_path, monkeypatch):
    """serve(features) starts the app with those endpoints and returns (backend, base URL)."""

    def no_sarvam(*args, **kwargs):
        raise AssertionError("the dashboard tests must not call Sarvam")

    for name in ("stt", "chat", "tts", "translate"):
        monkeypatch.setattr(sarvam, name, no_sarvam)
    running = []

    def start(features=EVERYTHING):
        backend = Backend()
        server = uvicorn.Server(uvicorn.Config(
            build_app(backend, tmp_path / "calls", features), host="127.0.0.1", port=0,
            log_level="warning", timeout_graceful_shutdown=1,
        ))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "the app server did not start"
            time.sleep(0.05)
        running.append((backend, server, thread))
        return backend, f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

    yield start
    for backend, server, thread in running:
        backend.closing.set()
        server.should_exit = True
        thread.join(10)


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
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield page
    context.close()
    assert errors == []


def open_dashboard(page, base_url, query=""):
    page.goto(f"{base_url}/dashboard/{query}")
    expect(page.locator("#status")).not_to_have_text("Connecting")


def open_history(page):
    item = page.locator("#history .history-item").first
    item.locator(".row").click()
    return item


def height_of(locator) -> float:
    return locator.bounding_box()["height"]


# ---------- the demo story ----------

def test_mock_mode_replays_the_story_and_reaches_the_evidence_card(page, serve):
    backend, base_url = serve(features=())
    page.clock.install(time=datetime.datetime(2026, 12, 26, 9, 30, tzinfo=datetime.timezone.utc))
    page.goto(f"{base_url}/dashboard/?mock=1")
    live = page.locator("#live .live-card")
    alert = page.locator("#alert")

    page.clock.run_for(12_000)
    expect(live.locator(".bubble p")).to_have_text([
        "Haan ji, main assistant bol rahi hoon. Kaun bol raha hai?",
        "Hello andi, nenu BlueDart courier nunchi Ramesh. Mee parcel customs lo aagipoyindi.",
        "Namaskaram andi. Parcel evari peru meeda undi? Tracking number cheppandi.",
    ])
    expect(live.locator(".risk")).to_contain_text("35%")
    expect(live.locator(".risk-reason")).to_have_text("Unverified official claim")
    expect(alert).to_be_hidden()

    page.clock.run_for(10_000)
    expect(alert).to_be_visible()
    expect(alert).to_contain_text("Asked for OTP")

    page.clock.run_for(7_000)
    expect(live.locator(".bubble.owner p")).to_have_text("Not interested, please don't call again")
    expect(live.locator(".bubble.agent p").last).to_have_text("Maaku aasakti ledu, dayachesi malli call cheyakandi.")
    expect(live.locator(".risk")).to_contain_text("95%")

    page.clock.run_for(15_000)
    card = page.locator("#fresh .summary-card")
    expect(card.locator(".card-top .verdict")).to_have_text("Scam")
    expect(card.locator(".ladder li[data-lit='true']")).to_have_count(5)  # the whole story, stage by stage
    expect(card.locator(".facts")).to_contain_text("Claims to be BlueDart courier 'Ramesh'")
    expect(card.locator(".facts")).to_contain_text("Asked for an OTP to release a parcel")
    expect(card.locator(".bubble p").nth(-2)).to_have_text("Sir, lekapothe parcel police ki velthundi!")
    expect(alert).to_be_hidden()

    evidence = card.locator(".evidence")
    report = evidence.locator(".evidence-text")
    for part in ("Claims to be BlueDart courier 'Ramesh'", "Asked for an OTP to release a parcel",
                 "Verdict: Scam", "mee phone ki OTP vachindi", "26 Dec 2026"):
        expect(report).to_contain_text(part)
    expect(evidence.get_by_role("link", name="Money already sent? Call 1930 now")).to_have_attribute(
        "href", "tel:1930")
    expect(evidence.get_by_role("link", name="Nothing lost? Report the number on Chakshu")).to_have_attribute(
        "href", "https://sancharsaathi.gov.in/sfc/")

    card.get_by_label("తెలుగు").check()
    card.locator(".listen").click()
    expect(card.locator(".briefing-text")).to_contain_text("OTP")
    expect(card.locator(".briefing-text")).to_have_attribute("lang", "te")
    assert card.locator("audio").get_attribute("src").startswith("data:audio/wav;base64,")
    page.wait_for_function("document.querySelector('#fresh audio').duration > 0.5")  # a playable wav
    assert backend.requests and not [r for r in backend.requests if r["path"].startswith("/api/")]


def test_mock_hang_up_ends_the_call_at_once(page, serve):
    _, base_url = serve(features=())
    page.clock.install()
    page.goto(f"{base_url}/dashboard/?mock=1")
    page.clock.run_for(22_000)

    page.locator("#hangup").click()
    page.clock.run_for(5_000)

    card = page.locator("#fresh .summary-card")
    expect(card.locator(".ended-by")).to_contain_text("warned the caller")
    expect(page.locator("#alert")).to_be_hidden()


# ---------- live updates ----------

def test_events_show_a_live_indicator_and_replace_polling(page, serve):
    backend, base_url = serve()
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    page.wait_for_timeout(2_000)  # lets the catch-up fetch finish
    fetched = len([r for r in backend.requests if r["path"] == "/api/calls"])

    backend.push(make_call(status="live", verdict=None))

    expect(page.locator("#live .live-card")).to_be_visible(timeout=1_000)
    page.wait_for_timeout(3_500)
    assert len([r for r in backend.requests if r["path"] == "/api/calls"]) == fetched


@pytest.mark.parametrize("broken", ["missing", "answers 404"])
def test_polling_takes_over_when_events_do_not_work(page, serve, broken):
    backend, base_url = serve(features=() if broken == "missing" else EVERYTHING)
    backend.gone.add("events")
    open_dashboard(page, base_url)

    backend.put(make_call(status="live", verdict=None))

    expect(page.locator("#live .live-card")).to_be_visible(timeout=4_000)
    expect(page.locator("#stream")).to_have_count(1)
    expect(page.locator("#stream")).to_be_hidden()
    asked = any(r["path"] == "/api/events" for r in backend.requests)
    assert asked == (broken == "answers 404"), "an endpoint the server does not list is never requested"


def test_a_dropped_stream_falls_back_to_polling(page, serve):
    backend, base_url = serve()
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()

    backend.failing["events"] = 503
    backend.closing.set()  # the stream ends and cannot be reopened

    expect(page.locator("#stream")).to_be_hidden(timeout=8_000)
    backend.put(make_call(status="live", verdict=None))
    expect(page.locator("#live .live-card")).to_be_visible(timeout=8_000)


# ---------- owner token ----------

def test_the_token_is_kept_and_sent_with_every_request(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    open_dashboard(page, base_url, "?token=s3cret")
    expect(page.locator("#stream")).to_be_visible()
    expect(page).to_have_url(f"{base_url}/dashboard/")

    item = open_history(page)
    item.locator(".listen").click()
    expect(item.locator(".briefing-text")).to_be_visible()
    open_dashboard(page, base_url)  # a later visit without ?token=

    api = [r for r in backend.requests if r["path"].startswith("/api/")]
    events = [r for r in api if r["path"] == "/api/events"]
    assert events and all(r["query"] == {"token": "s3cret"} for r in events)
    assert all(r["token"] == "s3cret" for r in api if r["path"] != "/api/events")
    assert backend.posts("/briefing")


def saved_token(page):
    return page.evaluate("localStorage.getItem('haanjiOwnerToken')")


def test_a_link_cannot_replace_a_saved_token_that_works(page, serve):
    backend, base_url = serve()
    backend.token = "s3cret"
    open_dashboard(page, base_url, "?token=s3cret")
    expect(page.locator("#stream")).to_be_visible()
    backend.requests.clear()

    open_dashboard(page, base_url, "?token=someone-elses")

    expect(page.locator("#stream")).to_be_visible()
    expect(page).to_have_url(f"{base_url}/dashboard/")
    assert saved_token(page) == "s3cret"
    api = [r for r in backend.requests if r["path"].startswith("/api/")]  # not the page load itself
    assert api and not [r for r in api if "someone-elses" in (r["token"], r["query"].get("token"))]


def test_a_link_replaces_a_saved_token_that_is_refused(page, serve):
    backend, base_url = serve()
    backend.token = "old"
    open_dashboard(page, base_url, "?token=old")
    expect(page.locator("#stream")).to_be_visible()
    backend.token = "new"

    open_dashboard(page, base_url, "?token=new")

    expect(page.locator("#locked")).to_be_hidden()
    expect(page.locator("#stream")).to_be_visible()  # the event stream was reopened with it
    expect(page).to_have_url(f"{base_url}/dashboard/")
    assert saved_token(page) == "new"


def test_the_token_link_is_not_left_in_history(page, serve):
    _, base_url = serve()
    open_dashboard(page, base_url, "?token=s3cret")

    page.go_back()

    expect(page).to_have_url("about:blank")


def test_a_refused_token_says_what_is_needed(page, serve):
    backend, base_url = serve()
    backend.failing["calls"] = 401
    open_dashboard(page, base_url)

    expect(page.locator("#status")).to_have_text("Needs owner link")


# ---------- scam banner and hang up ----------

def test_the_banner_clears_when_the_call_ends(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    alert = page.locator("#alert")
    expect(alert).to_be_visible()

    backend.push(make_call(status="ended"))

    expect(alert).to_be_hidden()


def test_a_finished_scam_does_not_take_the_hang_up_button_from_a_live_one(page, serve):
    backend, base_url = serve()
    backend.put(make_call("live", status="live", verdict=None))
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()

    backend.push(make_call("other", status="ended"))

    expect(page.locator("#fresh .summary-card")).to_be_visible()
    expect(page.locator("#alert-title")).to_have_text("Likely scam call in progress")
    expect(page.locator("#hangup")).to_be_visible()


def test_warn_and_hang_up_calls_the_endpoint_and_says_what_happens(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    alert = page.locator("#alert")
    expect(alert).to_contain_text("Kavalis will warn the caller and end the call")

    page.locator("#hangup").click()

    expect(page.locator("#hangup")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#hangup")).to_be_focused()
    expect(alert).to_be_visible()
    page.locator("#hangup").click(force=True)
    page.wait_for_timeout(300)
    assert len(backend.posts("/hangup")) == 1


def test_a_failed_hang_up_can_be_tried_again(page, serve):
    backend, base_url = serve()
    backend.failing["hangup"] = 500
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.locator("#hangup").click()

    expect(page.locator("#alert")).to_contain_text("Could not hang up")
    expect(page.locator("#hangup")).not_to_have_attribute("aria-disabled", "true")


def test_the_scam_warning_is_not_cut_off_on_a_phone(page, serve):
    backend, base_url = serve()
    call = make_call(status="live", verdict=None)
    call["live_risk"]["reason"] = "asks for a one time password, threatens a police case and rushes you " * 2
    backend.put(call)
    page.set_viewport_size(SMALL_PHONE)
    open_dashboard(page, base_url)

    body = page.locator("#alert-body")
    expect(body).to_contain_text("Do not share any codes or money.")
    assert body.evaluate("node => node.scrollHeight <= node.clientHeight + 1")
    assert page.locator(".alert-inner").evaluate("node => node.scrollHeight <= node.clientHeight + 1")
    for button in ("#hangup", "#alert-view", "#alert-close"):
        assert height_of(page.locator(button)) >= 48


def test_hang_up_stays_reachable_after_the_alert_is_dismissed(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.locator("#alert-close").click()

    expect(page.locator("#alert")).to_be_hidden()
    button = page.locator("#live .live-hangup button")
    expect(button).to_be_focused()
    expect(page.locator("#live .live-hangup")).to_contain_text("Kavalis will warn the caller and end the call")
    assert height_of(button) >= 48
    look = button.evaluate("node => [getComputedStyle(node).color, getComputedStyle(node).backgroundColor]")
    assert look == ["rgb(255, 255, 255)", "rgb(200, 30, 30)"], "white text needs the red behind it"
    button.click()
    expect(button).to_have_attribute("aria-disabled", "true")
    assert len(backend.posts("/hangup")) == 1


def test_the_live_card_offers_hang_up_only_when_the_risk_is_high(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None, scam=0.5))
    open_dashboard(page, base_url)
    button = page.locator("#live .live-hangup button")
    expect(button).to_have_count(1)
    expect(button).to_be_hidden()

    backend.push(make_call(status="live", verdict=None, scam=0.9))

    expect(button).to_be_visible()


def test_both_hang_up_buttons_share_one_request(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.locator("#hangup").click()

    button = page.locator("#live .live-hangup button")
    expect(button).to_have_attribute("aria-disabled", "true")
    button.click(force=True)
    page.wait_for_timeout(300)
    assert len(backend.posts("/hangup")) == 1


def test_a_hang_up_error_shows_at_both_buttons_and_a_retry_clears_both(page, serve):
    backend, base_url = serve()
    backend.failing["hangup"] = 500
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    errors = (page.locator("#hangup-error"), page.locator("#live .hangup-failure"))

    page.locator("#hangup").click()
    for error in errors:
        expect(error).to_contain_text("Could not hang up")

    backend.failing.clear()
    page.locator("#live .live-hangup button").click()
    for error in errors:
        expect(error).to_be_hidden()


def test_a_failure_after_the_alert_was_dismissed_is_not_silent(page, serve):
    backend, base_url = serve()
    backend.failing["hangup"] = 500
    backend.delays["hangup"] = 1.0
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.locator("#hangup").click()
    page.locator("#alert-close").click()

    expect(page.locator("#live .hangup-failure")).to_contain_text("Could not hang up")
    expect(page.locator("#alert")).to_be_visible()
    expect(page.locator("#hangup-error")).to_contain_text("Could not hang up")


@pytest.mark.parametrize("status", [409, 500])
def test_a_failure_that_arrives_after_the_call_ended_raises_no_alert(page, serve, status):
    backend, base_url = serve()
    backend.failing["hangup"] = status
    backend.delays["hangup"] = 1.0
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    page.wait_for_timeout(2_000)  # no more polling: nothing but events redraws the page

    page.locator("#hangup").click()
    backend.push(make_call(status="ended", ended_by="caller"))  # the caller got there first
    expect(page.locator("#alert")).to_be_hidden()
    page.wait_for_timeout(1_800)  # the failure has arrived by now

    expect(page.locator("#alert")).to_be_hidden()


def fully_shown(page, selector) -> bool:
    """Every pixel of it is on screen now: no scrolling box around it cuts any of it off."""
    return page.locator(selector).evaluate("""node => {
        const box = node.getBoundingClientRect();
        let top = 0, left = 0, right = window.innerWidth, bottom = window.innerHeight;
        for (let parent = node.parentElement; parent; parent = parent.parentElement) {
            if (getComputedStyle(parent).overflow === "visible" || parent === document.body
                    || parent === document.documentElement) continue;
            const frame = parent.getBoundingClientRect();
            top = Math.max(top, frame.top);
            left = Math.max(left, frame.left);
            right = Math.min(right, frame.right);
            bottom = Math.min(bottom, frame.bottom);
        }
        return box.height > 0 && box.top >= top - 1 && box.bottom <= bottom + 1
            && box.left >= left - 1 && box.right <= right + 1;
    }""")


@pytest.mark.parametrize("width, height", [
    (320, 568), (360, 640), (375, 667), (568, 320), (620, 700), (667, 375), (844, 390)])
def test_the_alert_stays_usable_with_text_twice_the_size(page, serve, width, height):
    backend, base_url = serve()
    backend.failing["hangup"] = 500
    backend.put(make_call(status="live", verdict=None))
    page.set_viewport_size({"width": width, "height": height})
    open_dashboard(page, base_url)
    expect(page.locator("#alert")).to_be_visible()
    page.add_style_tag(content="html { font-size: 200% }")
    page.wait_for_timeout(500)

    def check(state):
        for selector in ("#alert-title", "#alert-close", "#hangup"):
            assert fully_shown(page, selector), f"{selector} is out of view {state}"
        assert height_of(page.locator("#hangup")) <= 120, "one or two lines, not a column of words"
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    check("before hanging up")
    page.locator("#hangup").click()
    expect(page.locator("#hangup-error")).to_be_visible()
    page.locator(".alert-inner").evaluate("node => node.scrollTop = 0")
    check("after a failed hang up")

    # the rest is one scroll away, never squeezed to nothing
    for selector in ("#alert-body", "#hangup-note", "#hangup-error"):
        page.locator(selector).scroll_into_view_if_needed()
        assert height_of(page.locator(selector)) >= 20
    assert page.locator("#hangup").bounding_box()["x"] == pytest.approx(
        page.locator("#hangup-note").bounding_box()["x"], abs=1), "buttons line up with the words"


def test_the_card_keeps_hang_up_when_the_score_dips(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    page.locator("#alert-close").click()

    backend.push(make_call(status="live", verdict=None, scam=0.5))

    expect(page.locator("#live .risk")).to_contain_text("50%")
    expect(page.locator("#live .live-hangup button")).to_be_visible()


def test_a_hang_up_already_asked_for_is_shown_after_a_reload(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None, hangup_requested=True))
    open_dashboard(page, base_url)

    for button in (page.locator("#hangup"), page.locator("#live .live-hangup button")):
        expect(button).to_have_text("Ending the call…")
        expect(button).to_have_attribute("aria-disabled", "true")


def test_the_focus_ring_shows_on_the_red_alert(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.keyboard.press("Tab")

    focused = page.locator("#alert :focus-visible")
    expect(focused).to_have_count(1)
    assert focused.evaluate("node => getComputedStyle(node).outlineColor") == "rgb(255, 255, 255)"


def test_view_shows_the_top_of_the_live_card_below_the_alert(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    page.set_viewport_size(SMALL_PHONE)
    page.emulate_media(reduced_motion="reduce")
    open_dashboard(page, base_url)

    page.locator("#alert-view").click()

    page.wait_for_timeout(300)
    alert = page.locator("#alert").bounding_box()
    assert page.locator("#live .live-head").bounding_box()["y"] >= alert["y"] + alert["height"]


def test_tabbing_through_the_alert_does_not_move_the_page(page, serve):
    backend, base_url = serve()
    for number in range(12):
        backend.put(make_call(f"c{number}"))
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    expect(page.locator("#alert")).to_be_visible()
    page.wait_for_timeout(500)  # the banner slides in first
    page.evaluate("scrollTo(0, 600)")

    page.locator("#alert-close").evaluate("node => node.focus()")
    page.keyboard.press("Tab")
    page.wait_for_timeout(300)

    assert page.evaluate("scrollY") == 600


def test_history_stays_readable_with_text_twice_the_size(page, serve):
    backend, base_url = serve()
    backend.put(make_call(verdict="genuine", scam=0.05))
    page.set_viewport_size(SMALL_PHONE)
    open_dashboard(page, base_url)

    page.add_style_tag(content="html { font-size: 200% }")

    row = page.locator("#history .row")
    assert row.locator(".row-text").bounding_box()["width"] >= 150
    assert row.locator(".row-when").evaluate("node => node.getBoundingClientRect().right") <= SMALL_PHONE["width"]
    assert row.evaluate("node => node.scrollWidth <= node.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("width, stacked", [(360, True), (375, True), (860, True), (1920, False)])
def test_every_history_row_is_laid_out_the_same_way(page, serve, width, stacked):
    backend, base_url = serve()
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    backend.put(make_call("old", started_at="2026-03-02T09:30:00.000Z"))  # shows a date and a time
    backend.put(make_call("today", started_at=now))  # shows only a time
    page.set_viewport_size({"width": width, "height": 800})
    open_dashboard(page, base_url)

    rows = page.locator("#history .row")
    expect(rows).to_have_count(2)

    assert height_of(rows.nth(0)) == height_of(rows.nth(1))
    for row in (rows.nth(0), rows.nth(1)):
        text = row.locator(".row-text").bounding_box()
        below = row.locator(".row-side").bounding_box()["y"] >= text["y"] + text["height"]
        assert below == stacked


def test_without_the_token_it_does_not_claim_there_were_no_calls(page, serve):
    backend, base_url = serve()
    backend.failing["calls"] = 401
    open_dashboard(page, base_url)

    expect(page.locator("#locked")).to_contain_text("?token=")
    expect(page.locator("#history-empty")).to_have_count(1)
    expect(page.locator("#history-empty")).to_be_hidden()


def test_an_empty_history_is_said_only_after_it_loaded(page, serve):
    backend, base_url = serve()
    open_dashboard(page, base_url)

    expect(page.locator("#history-empty")).to_be_visible()
    expect(page.locator("#locked")).to_have_count(1)
    expect(page.locator("#locked")).to_be_hidden()


# ---------- summary states ----------

@pytest.mark.parametrize("state, text", [
    ("pending", "writing the summary"),
    ("empty", "did not say anything"),
    ("failed", "could not be written"),
])
def test_each_summary_state_is_shown(page, serve, state, text):
    backend, base_url = serve()
    backend.put(make_call(verdict=None, scam=0.1, summary_status=state))
    open_dashboard(page, base_url)

    item = open_history(page)

    expect(item.locator(".summary")).to_contain_text(text)
    expect(item.locator(".summary .retry")).to_have_count(1 if state == "failed" else 0)
    expect(item.locator(".row .verdict")).to_have_text("Checking" if state == "pending" else "No verdict")


def test_retrying_a_failed_summary_shows_the_new_one(page, serve):
    backend, base_url = serve()
    backend.put(make_call(verdict=None, summary_status="failed"))
    open_dashboard(page, base_url)
    item = open_history(page)

    item.locator(".retry").click()

    expect(item.locator(".two-line")).to_have_text("A fake bank call.")
    assert len(backend.posts("/summary/retry")) == 1


def test_a_slow_retry_cannot_be_sent_twice_while_polling(page, serve):
    backend, base_url = serve(features=("retry",))  # no events, so polling keeps reading "failed"
    backend.delays["retry"] = 3.5
    backend.put(make_call(verdict=None, summary_status="failed"))
    open_dashboard(page, base_url)
    item = open_history(page)

    item.locator(".retry").click()
    page.wait_for_timeout(2_200)  # past the next poll

    assert item.locator(".retry").count() == 0, "the button came back while the retry was still running"
    assert "writing the summary" in item.locator(".summary").text_content()
    expect(item.locator(".two-line")).to_have_text("A fake bank call.")
    assert len(backend.posts("/summary/retry")) == 1


def test_a_summary_never_says_writing_forever(page, serve):
    backend, base_url = serve()
    backend.put(make_call(verdict=None))
    page.clock.install()
    open_dashboard(page, base_url)
    item = open_history(page)
    expect(item.locator(".summary")).to_contain_text("writing the summary")

    page.clock.run_for(60_000)

    expect(item.locator(".summary")).to_contain_text("taking longer than usual")
    expect(item.locator(".summary .retry")).to_be_visible()


def test_an_owner_reply_the_server_gave_up_on_is_not_shown_as_delivered(page, serve):
    backend, base_url = serve()
    call = make_call()
    call["transcript"].append({"role": "owner", "text": "Call tomorrow", "ts": "", "failed": True})
    backend.put(call)
    open_dashboard(page, base_url)

    item = open_history(page)

    expect(item.locator(".bubble.owner .speaker")).to_have_text("You · not delivered")


# ---------- briefing, evidence, block ----------

def test_briefing_speaks_the_chosen_language(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    open_dashboard(page, base_url)
    item = open_history(page)
    listen = item.locator(".listen")
    expect(listen).to_contain_text("Suniye / వినండి")
    expect(listen).to_contain_text("Listen for Amma / Papa")
    assert height_of(listen) >= 48

    item.get_by_label("தமிழ்").check()
    listen.click()

    expect(item.locator(".briefing-text")).to_have_text("Briefing in ta-IN")
    expect(item.locator("audio")).to_be_visible()


def test_a_briefing_that_is_not_ready_says_so(page, serve):
    backend, base_url = serve()
    backend.failing["briefing"] = 409
    backend.put(make_call())
    open_dashboard(page, base_url)
    item = open_history(page)

    item.locator(".listen").click()

    expect(item.locator(".briefing-status")).to_contain_text("not ready yet")
    expect(item.locator(".listen")).to_be_visible()


def test_copy_puts_the_report_on_the_clipboard(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    open_dashboard(page, base_url)
    item = open_history(page)

    item.get_by_role("button", name="Copy").click()

    expect(item.locator(".evidence-status")).to_contain_text("Copied")
    copied = page.evaluate("navigator.clipboard.readText()")
    assert copied.replace("\r\n", "\n") == item.locator(".evidence-text").text_content()
    assert "Apna OTP batao." in copied


def test_a_genuine_call_has_no_evidence_card(page, serve):
    backend, base_url = serve()
    backend.put(make_call(verdict="genuine", scam=0.1))
    open_dashboard(page, base_url)

    item = open_history(page)

    expect(item.locator(".listen")).to_be_visible()
    expect(item.locator(".evidence")).to_be_hidden()


def test_block_survives_a_reload(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    open_dashboard(page, base_url)
    open_history(page).get_by_role("button", name="Block").click()

    page.reload()

    expect(open_history(page).locator(".btn-block")).to_have_attribute("aria-pressed", "true")


# ---------- never "safe", and never share an OTP ----------

GREEN = "rgb(20, 108, 52)"  # --genuine
SAFETY_LINE = "Never share a bank or UPI OTP or PIN on a call, whatever the score says."


@pytest.mark.parametrize("scored", [True, False])
def test_a_live_call_is_never_shown_as_genuine(page, serve, scored):
    backend, base_url = serve()
    call = make_call(status="live", verdict=None, scam=0.05)
    if not scored:
        call["live_risk"] = None
    backend.put(call)
    open_dashboard(page, base_url)

    risk = page.locator("#live .risk")

    expect(risk).to_contain_text("No scam signals detected yet")
    assert risk.locator("strong").evaluate("node => getComputedStyle(node).color") != GREEN
    assert risk.locator("strong").evaluate("node => getComputedStyle(node, '::before').content") != "none"
    assert "genuine" not in page.locator("main").inner_text().lower()


def test_a_genuine_verdict_says_no_scam_signals(page, serve):
    backend, base_url = serve()
    backend.put(make_call(verdict="genuine", scam=0.05))
    open_dashboard(page, base_url)

    item = open_history(page)

    badge = item.locator(".row .verdict")
    expect(badge).to_have_text("No scam signals detected")
    assert badge.evaluate("node => getComputedStyle(node, '::before').content") != "none"
    assert "genuine" not in item.inner_text().lower()


def test_the_safety_line_is_always_on_screen(page, serve):
    backend, base_url = serve()
    for number in range(12):
        backend.put(make_call(f"c{number}"))
    page.set_viewport_size(SMALL_PHONE)
    open_dashboard(page, base_url)
    footer = page.get_by_role("contentinfo")
    expect(footer).to_contain_text(SAFETY_LINE)

    for offset in (0, 100_000):
        page.mouse.wheel(0, offset)
        page.wait_for_timeout(300)
        expect(footer).to_be_in_viewport(ratio=0.99)
    last = page.locator("#history .history-item").last.bounding_box()
    assert last["y"] + last["height"] <= footer.bounding_box()["y"], "the footer hides the last call"


# ---------- endpoints that are not there yet ----------

def test_controls_are_hidden_when_the_server_lacks_the_endpoints(page, serve):
    backend, base_url = serve(features=())
    backend.put(make_call("live", status="live", verdict=None))
    backend.put(make_call("old", verdict=None, summary_status="failed"))
    console = []
    page.on("console", lambda message: message.type == "error" and console.append(message.text))
    open_dashboard(page, base_url)
    item = open_history(page)

    expect(page.locator("#alert")).to_be_visible()
    for control in (page.locator("#hangup"), page.locator("#hangup-note"), page.locator(".live-hangup"),
                    item.locator(".retry"), item.locator(".briefing")):
        expect(control).to_have_count(1)
        expect(control).to_be_hidden()
    assert console == []


@pytest.mark.parametrize("feature", ["hangup", "retry", "briefing"])
def test_a_control_hides_when_its_endpoint_answers_404(page, serve, feature):
    backend, base_url = serve()
    backend.gone.add(feature)
    if feature == "hangup":
        backend.put(make_call(status="live", verdict=None))
    else:
        backend.put(make_call(verdict=None, summary_status="failed"))
    open_dashboard(page, base_url)
    if feature == "hangup":
        control = page.locator("#hangup")
    else:
        control = open_history(page).locator(".retry" if feature == "retry" else ".listen")

    control.click()

    if feature == "retry":  # the button also goes while the summary is pending, so wait for the answer
        expect(page.locator("#history .summary")).to_contain_text("could not be written")
    expect(control).to_be_hidden()


# ---------- takeover (RIS-11 review findings) ----------

def test_sending_a_reply_keeps_keyboard_focus(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None, scam=0.1))
    open_dashboard(page, base_url)
    chip = page.locator(".quick-reply").first

    chip.focus()
    page.keyboard.press("Enter")

    expect(chip).to_have_attribute("aria-disabled", "true")
    expect(chip).to_be_focused()
    expect(page.locator(".waiting")).to_contain_text("Leave it with the security guard")
    expect(chip).to_be_focused()


def test_a_send_error_stays_on_screen(page, serve):
    backend, base_url = serve()
    backend.failing["owner_message"] = 429
    backend.put(make_call(status="live", verdict=None, scam=0.1))
    page.clock.install()
    open_dashboard(page, base_url)

    page.locator(".quick-reply").first.click()
    error = page.locator(".send-error")
    expect(error).to_contain_text("Wait until your earlier messages are spoken")
    page.clock.run_for(20_000)

    expect(error).to_be_visible()


def test_the_meter_is_still_with_reduced_motion_and_targets_are_large(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    backend.put(make_call("old"))
    page.emulate_media(reduced_motion="reduce")
    page.set_viewport_size(SMALL_PHONE)
    open_dashboard(page, base_url)
    page.evaluate("document.getElementById('notify').hidden = false")  # the fullest top bar

    assert page.locator(".meter-fill").evaluate("node => getComputedStyle(node).transitionDuration") == "0s"
    item = open_history(page)
    for selector in (".quick-reply", ".btn-send", ".say input"):
        assert height_of(page.locator(selector).first) >= 48
    for selector in (".btn", ".btn-block", ".listen", ".lang", ".evidence a", ".evidence button"):
        assert height_of(item.locator(selector).first) >= 48
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_the_safety_line_stops_sticking_when_it_would_cover_the_page(page, serve):
    _, base_url = serve()
    page.set_viewport_size({"width": 320, "height": 568})
    open_dashboard(page, base_url)
    footer = page.locator(".safety")
    expect(footer).to_have_css("position", "sticky")

    page.add_style_tag(content="html { font-size: 200% }")

    expect(footer).to_have_css("position", "static")
    expect(footer).to_contain_text(SAFETY_LINE)


@pytest.mark.parametrize("comes_back", ["for a second call", "after a failed hang up from the card"])
def test_an_alert_that_comes_back_opens_at_its_title(page, serve, comes_back):
    backend, base_url = serve()
    backend.failing["hangup"] = 500
    backend.put(make_call(status="live", verdict=None))
    page.set_viewport_size({"width": 320, "height": 568})
    open_dashboard(page, base_url)
    expect(page.locator("#alert")).to_be_visible()
    page.add_style_tag(content="html { font-size: 200% }")
    page.wait_for_timeout(500)
    page.locator(".alert-inner").evaluate("node => node.scrollTop = node.scrollHeight")

    if comes_back == "for a second call":
        backend.push(make_call(verdict="scam"))
        expect(page.locator("#alert")).to_be_hidden()
        backend.push(make_call(call_id="second", status="live", verdict=None))
    else:
        page.locator("#alert-close").evaluate("node => node.click()")  # no scrolling to reach it
        expect(page.locator("#alert")).to_be_hidden()
        page.locator(".live-hangup button").click()
    expect(page.locator("#alert")).to_be_visible()
    page.wait_for_timeout(500)

    for selector in ("#alert-title", "#alert-close", "#hangup"):
        assert fully_shown(page, selector), f"{selector} is out of view"


# ---------- a call the server forgot, which is not a missing endpoint ----------


@pytest.mark.parametrize("feature", ["hangup", "retry", "briefing"])
def test_a_forgotten_call_does_not_take_the_control_from_other_calls(page, serve, feature):
    backend, base_url = serve()
    backend.forgotten.add(feature)
    if feature == "hangup":
        backend.put(make_call(status="live", verdict=None))
    else:
        backend.put(make_call(verdict=None, summary_status="failed"))
    open_dashboard(page, base_url)
    if feature == "hangup":
        control, said = page.locator("#hangup"), page.locator("#hangup-error")
    else:
        row = open_history(page)
        control = row.locator(".retry" if feature == "retry" else ".listen")
        said = page.locator("#history .retry-failure p" if feature == "retry" else "#history .briefing-status")

    control.click()

    expect(said).to_have_text("The server no longer has this call.")
    expect(control).to_be_visible()
    expect(page.locator("body")).not_to_have_class(f"no-{feature}")


# ---------- nothing more is said once the call is being ended ----------


def test_no_message_can_be_sent_after_asking_to_hang_up(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None, pending_owner_messages=[{"text": "Wait"}]))
    open_dashboard(page, base_url)
    takeover = page.locator("#live .takeover")

    page.locator("#hangup").click()

    expect(takeover).to_contain_text("Ending the call, so nothing more can be said.")
    expect(takeover.locator(".waiting")).to_contain_text("Not said, the call is ending: Wait")
    expect(takeover.locator("input")).to_have_attribute("readonly", "")
    expect(takeover.locator(".queued")).to_have_count(0)
    for button in takeover.locator("button").all():
        expect(button).to_have_attribute("aria-disabled", "true")
    takeover.locator(".quick-reply").first.click(force=True)
    takeover.locator("input").press("Enter")
    page.wait_for_timeout(500)
    assert not backend.posts("/owner_message")


def test_messages_can_be_sent_again_when_the_hang_up_fails(page, serve):
    backend, base_url = serve()
    backend.failing["hangup"] = 500
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    takeover = page.locator("#live .takeover")

    page.locator("#hangup").click()

    expect(page.locator("#hangup-error")).to_be_visible()
    expect(takeover.locator(".quick-reply").first).to_have_attribute("aria-disabled", "false")
    expect(takeover.locator("input")).not_to_have_attribute("readonly", "")
    expect(takeover.locator(".closing")).to_be_hidden()


def test_a_hang_up_asked_for_elsewhere_also_stops_messages(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()

    backend.push(make_call(status="live", verdict=None, hangup_requested=True))

    expect(page.locator("#live .takeover .quick-reply").first).to_have_attribute("aria-disabled", "true")


# ---------- no warning gets lost ----------


def two_live_scams(page, serve):
    backend, base_url = serve()
    backend.put(make_call("first", status="live", verdict=None))
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "first")
    return backend


def test_a_covered_live_warning_returns_when_the_newer_call_ends(page, serve):
    backend = two_live_scams(page, serve)
    backend.push(make_call("second", status="live", verdict=None))
    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "second")

    backend.push(make_call("second"))

    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "first")
    expect(page.locator("#alert")).to_be_visible()


def test_dismissing_a_warning_shows_the_live_one_it_covered(page, serve):
    backend = two_live_scams(page, serve)
    backend.push(make_call("second", status="live", verdict=None))
    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "second")

    page.locator("#alert-close").click()

    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "first")
    expect(page.locator("#alert")).to_be_visible()


def test_a_dismissed_warning_does_not_return(page, serve):
    backend = two_live_scams(page, serve)
    page.locator("#alert-close").click()
    backend.push(make_call("second", status="live", verdict=None))
    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "second")

    backend.push(make_call("second"))

    expect(page.locator("#alert")).to_be_hidden()


def test_a_scam_that_finished_under_a_live_warning_is_announced_after_it(page, serve):
    backend = two_live_scams(page, serve)
    backend.push(make_call("other"))
    expect(page.locator("#fresh .summary-card")).to_be_visible()

    backend.push(make_call("first", scam=0.1, verdict="genuine"))

    expect(page.locator("#alert-title")).to_have_text("Scam call detected")
    expect(page.locator("#alert-body")).to_have_text("A fake bank call.")


# ---------- the remaining paths ----------


def test_dismissing_without_a_hang_up_button_moves_to_the_live_card(page, serve):
    backend, base_url = serve(features=("events",))
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.locator("#alert-close").click()

    expect(page.locator("#live .live-card")).to_be_focused()


def test_hanging_up_a_call_that_just_ended_says_so(page, serve):
    backend, base_url = serve()
    backend.failing["hangup"] = 409
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.locator("#hangup").click()

    expect(page.locator("#hangup-error")).to_have_text("The call has already ended.")


def test_a_scam_alert_also_sends_a_notification_when_allowed(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    page.add_init_script("""
        window.sent = [];
        window.Notification = class { constructor(title, options) { window.sent.push([title, options.tag]); } };
        window.Notification.permission = 'granted';
    """)

    open_dashboard(page, base_url)

    expect(page.locator("#alert")).to_be_visible()
    assert page.evaluate("window.sent") == [["Kavalis: likely scam call in progress", "c1"]]


def test_a_finished_warning_covered_by_a_live_one_returns_after_it(page, serve):
    backend, base_url = serve()
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    backend.push(make_call("done"))
    expect(page.locator("#alert-title")).to_have_text("Scam call detected")

    backend.push(make_call("now", status="live", verdict=None))
    expect(page.locator("#alert-title")).to_have_text("Likely scam call in progress")
    backend.push(make_call("now", scam=0.1, verdict="genuine"))

    expect(page.locator("#alert-title")).to_have_text("Scam call detected")
    expect(page.locator("#alert")).to_be_visible()


def contrast(locator) -> float:
    """WCAG contrast ratio between an element's text and its own background."""
    def luminance(rgb: str) -> float:
        channels = [int(v) / 255 for v in re.findall(r"\d+", rgb)[:3]]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    text, back = locator.evaluate("node => [getComputedStyle(node).color, getComputedStyle(node).backgroundColor]")
    light, dark = sorted((luminance(text), luminance(back)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_the_locked_message_controls_stay_readable(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.locator("#hangup").click()

    for selector in ("#live .quick-reply", "#live .btn-send"):
        control = page.locator(selector).first
        expect(control).to_have_attribute("aria-disabled", "true")
        expect(control).to_have_css("opacity", "1")
        expect(control).to_have_css("cursor", "not-allowed")
        expect(control).to_have_css("border-style", "dashed")  # a cue that is not only colour
        assert contrast(control) >= 4.5, selector


def test_a_covered_call_that_dipped_alerts_again_when_it_climbs(page, serve):
    backend = two_live_scams(page, serve)
    backend.push(make_call("second", status="live", verdict=None))
    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "second")
    backend.push(make_call("first", status="live", verdict=None, scam=0.65))
    backend.push(make_call("second"))
    expect(page.locator("#alert")).to_be_hidden()

    backend.push(make_call("first", status="live", verdict=None, scam=0.99))

    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "first")
    expect(page.locator("#alert")).to_be_visible()


def test_a_dismissed_call_that_dips_and_climbs_stays_dismissed(page, serve):
    backend = two_live_scams(page, serve)
    page.locator("#alert-close").click()
    backend.push(make_call("second", status="live", verdict=None))
    backend.push(make_call("first", status="live", verdict=None, scam=0.65))
    backend.push(make_call("second"))
    expect(page.locator("#alert")).to_be_hidden()

    backend.push(make_call("first", status="live", verdict=None, scam=0.99))

    expect(page.locator("#live .live-card")).to_contain_text("99%")
    expect(page.locator("#alert")).to_be_hidden()


def finished(call_id: str, line: str) -> dict:
    call = make_call(call_id)
    call["summary"]["two_line"] = line
    return call


def test_view_goes_to_the_viewed_call_then_shows_the_warning_it_covered(page, serve):
    backend, base_url = serve()
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    backend.push(finished("one", "First fake call."))
    expect(page.locator("#alert-body")).to_have_text("First fake call.")
    backend.push(finished("two", "Second fake call."))
    expect(page.locator("#alert-body")).to_have_text("Second fake call.")
    page.evaluate("Element.prototype.scrollIntoView = function () { window.scrolledTo = this.textContent; }")

    page.locator("#alert-view").click()

    assert "Second fake call." in page.evaluate("window.scrolledTo")
    expect(page.locator("#alert-body")).to_have_text("First fake call.")


def test_a_forgotten_call_does_not_reopen_a_dismissed_alert(page, serve):
    backend, base_url = serve()
    backend.forgotten.add("hangup")
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    page.locator("#alert-close").click()

    page.locator(".live-hangup button").click()

    expect(page.locator(".hangup-failure")).to_have_text("The server no longer has this call.")
    expect(page.locator("#alert")).to_be_hidden()


def test_a_visible_alert_does_not_jump_when_a_hang_up_fails(page, serve):
    backend, base_url = serve()
    backend.failing["hangup"] = 500
    backend.put(make_call(status="live", verdict=None))
    page.set_viewport_size({"width": 320, "height": 568})
    open_dashboard(page, base_url)
    page.add_style_tag(content="html { font-size: 200% }")
    box = page.locator(".alert-inner")
    box.evaluate("node => node.scrollTop = 80")

    page.locator(".live-hangup button").evaluate("node => node.click()")

    expect(page.locator("#hangup-error")).to_be_visible()
    assert box.evaluate("node => node.scrollTop") == 80


def test_a_message_still_on_its_way_at_hang_up_is_not_promised(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)

    page.locator("#live .quick-reply").first.click()  # the server takes 0.3 s to answer
    page.locator("#hangup").click()

    expect(page.locator("#toast")).to_have_text("The call is ending, so Kavalis may not say it")


# ---------- screen readers and the keyboard ----------


def test_an_unchanged_update_leaves_the_alert_alone(page, serve):
    """It is a live region: rewriting it makes a screen reader say the warning again."""
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    expect(page.locator("#alert")).to_be_visible()
    page.wait_for_timeout(500)
    page.evaluate("""() => {
        window.changes = 0;
        new MutationObserver((records) => { window.changes += records.length; })
            .observe(document.getElementById('alert'),
                     { subtree: true, childList: true, characterData: true, attributes: true });
    }""")

    for _ in range(3):
        backend.push(make_call(status="live", verdict=None))
    page.wait_for_timeout(1_500)

    assert page.evaluate("window.changes") == 0


@pytest.mark.parametrize("button", ["#alert-view", "#alert-close"])
@pytest.mark.parametrize("where", ["fresh", "history"])
def test_closing_a_finished_warning_leaves_the_keyboard_on_its_call(page, serve, button, where):
    backend, base_url = serve()
    if where == "fresh":
        open_dashboard(page, base_url)
        expect(page.locator("#stream")).to_be_visible()
        backend.push(make_call())
        target = page.locator("#fresh .summary-card")
    else:  # a call that was live when the page loaded, and failed to get a summary until later
        backend.put(make_call(verdict=None, summary_status="pending"))
        open_dashboard(page, base_url)
        expect(page.locator("#stream")).to_be_visible()
        backend.push(make_call())
        target = page.locator("#history .row")
    expect(page.locator("#alert")).to_be_visible()

    page.locator(button).press("Enter")

    expect(page.locator("#alert")).to_be_hidden()
    expect(target).to_be_focused()


def test_a_warning_that_closes_itself_hands_the_keyboard_to_the_call(page, serve):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    page.locator("#hangup").focus()

    backend.push(make_call(scam=0.1, verdict="genuine"))

    expect(page.locator("#alert")).to_be_hidden()
    expect(page.locator("#fresh .summary-card")).to_be_focused()


def test_the_no_scam_signals_tag_is_readable(page, serve):
    backend, base_url = serve()
    backend.put(make_call(scam=0.1, verdict="genuine"))
    open_dashboard(page, base_url)

    tag = page.locator("#history .verdict.small")

    expect(tag).to_contain_text("No scam signals")
    assert contrast(tag) >= 4.5


def test_enter_never_hangs_up_a_call_the_banner_has_just_switched_to(page, serve):
    backend = two_live_scams(page, serve)
    backend.push(make_call("second", status="live", verdict=None))
    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "second")
    page.locator("#hangup").focus()

    backend.push(make_call("second"))  # the covered first call returns to the banner
    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "first")

    expect(page.locator("#alert-view")).to_be_focused()
    page.keyboard.press("Enter")
    page.wait_for_timeout(500)
    assert not backend.posts("/hangup")


def test_a_newer_scam_takes_the_keyboard_off_hang_up(page, serve):
    backend = two_live_scams(page, serve)
    page.locator("#hangup").focus()

    backend.push(make_call("second", status="live", verdict=None))

    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "second")
    expect(page.locator("#alert-view")).to_be_focused()


def test_a_finished_warning_that_takes_over_also_takes_the_keyboard(page, serve):
    backend = two_live_scams(page, serve)
    backend.push(make_call("other"))
    expect(page.locator("#fresh .summary-card")).to_be_visible()
    page.locator("#hangup").focus()

    backend.push(make_call("first", scam=0.1, verdict="genuine"))

    expect(page.locator("#alert-title")).to_have_text("Scam call detected")
    expect(page.locator("#alert-view")).to_be_focused()


def test_a_new_warning_does_not_pull_the_keyboard_out_of_the_message_box(page, serve):
    backend = two_live_scams(page, serve)
    box = page.locator("#say-first")
    box.focus()

    backend.push(make_call("second", status="live", verdict=None))

    expect(page.locator("#hangup")).to_have_attribute("data-hangup", "second")
    expect(box).to_be_focused()


@pytest.mark.parametrize("on", [".btn-hangup", ".takeover input"])
def test_the_keyboard_follows_a_live_card_to_its_finished_card(page, serve, on):
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    page.locator("#alert-close").click()
    page.locator(f"#live {on}").focus()

    backend.push(make_call(scam=0.1, verdict="genuine"))

    expect(page.locator("#fresh .summary-card")).to_be_focused()


def test_the_call_ending_note_is_announced_from_a_region_already_on_screen(page, serve):
    """Screen readers often miss a status region that appears together with its words."""
    backend, base_url = serve()
    backend.put(make_call(status="live", verdict=None))
    open_dashboard(page, base_url)
    note = page.locator("#live .closing")
    expect(note).to_have_attribute("role", "status")
    assert note.evaluate("node => [getComputedStyle(node).display, node.textContent]") == ["block", ""]

    page.locator("#hangup").click()

    expect(note).to_have_text("Ending the call, so nothing more can be said.")


def test_summary_progress_is_announced_from_a_region_that_stays(page, serve):
    backend, base_url = serve()
    backend.put(make_call("old", verdict=None, summary_status="failed"))
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    region = page.locator("#announce")
    expect(region).to_have_attribute("role", "status")
    expect(region).to_have_text("")  # past calls are not read out on load

    backend.push(make_call(verdict=None, summary_status="pending"))
    expect(region).to_contain_text("writing the summary")
    backend.push(make_call(verdict=None, summary_status="failed"))
    expect(region).to_contain_text("could not be written")
    backend.push(make_call())
    expect(region).to_have_text("The summary is ready.")


def test_a_summary_that_was_never_waited_for_is_not_announced(page, serve):
    backend, base_url = serve()
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()

    backend.push(make_call())

    expect(page.locator("#fresh .summary-card")).to_be_visible()
    expect(page.locator("#announce")).to_have_text("")


def test_the_listen_button_says_which_language_each_word_is(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    open_dashboard(page, base_url)

    listen = open_history(page).locator(".listen")

    expect(listen.locator('[lang="hi-Latn"]')).to_have_text("Suniye")
    expect(listen.locator('[lang="te"]')).to_have_text("వినండి")


def test_a_finished_card_keeps_its_verdict_and_time_whole_at_double_text_size(page, serve):
    backend, base_url = serve()
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    # An older call shows its date as well as its time, the longest the line gets.
    backend.push(make_call(started_at="2026-12-20T09:30:00.000Z"))
    page.locator("#alert-close").click()
    page.add_style_tag(content="html { font-size: 200% }")

    lines = """node => { const s = getComputedStyle(node);
        return (node.clientHeight - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom)) / parseFloat(s.lineHeight); }"""
    parts = page.locator("#fresh .card-top .meta-part")
    expect(parts).to_have_text(["Hindi", re.compile(r"20 Dec|Dec 20")])
    for width in (1280, 390):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.locator("#fresh .card-top .verdict").evaluate(lines) < 1.5, f"the verdict is split at {width}px"
        for part in parts.all():
            assert part.evaluate(lines) < 1.5, f"{part.text_content()!r} is split at {width}px"
        inside = """node => node.getBoundingClientRect().right <= node.closest('.card-top').getBoundingClientRect().right + 0.5"""
        assert page.locator("#fresh .card-top .meta").evaluate(inside), f"the time runs off the card at {width}px"


# ---------- the last UI review pass ----------


def test_the_toast_is_on_the_page_before_it_has_anything_to_say(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    open_dashboard(page, base_url)
    toast = page.locator("#toast")
    expect(toast).to_have_attribute("role", "status")
    expect(toast).to_have_attribute("aria-live", "polite")
    assert toast.evaluate("node => getComputedStyle(node).display") != "none"
    assert height_of(toast) <= 1, "not seen until it speaks"

    open_history(page).locator(".btn-block").click()

    expect(toast).to_have_text("Marked as blocked on this device only. It does not stop their calls.")
    assert height_of(toast) > 20


def failed_retry(page, serve):
    backend, base_url = serve()
    backend.failing["retry"] = 500
    backend.put(make_call(verdict=None, summary_status="failed"))
    open_dashboard(page, base_url)
    item = open_history(page)
    item.locator(".retry").click()
    error = item.locator(".retry-failure")
    expect(error).to_contain_text("Could not retry. Please try again.")
    return backend, item, error


def test_a_retry_error_stays_until_it_is_dismissed(page, serve):
    _, _, error = failed_retry(page, serve)
    expect(error).to_have_attribute("role", "alert")
    page.wait_for_timeout(3_500)
    expect(error).to_be_visible()
    dismiss = error.get_by_role("button", name="Dismiss")
    assert height_of(dismiss) >= 48

    dismiss.click()

    expect(error).to_have_count(0)


def test_a_retry_that_succeeds_clears_the_error(page, serve):
    backend, item, error = failed_retry(page, serve)
    del backend.failing["retry"]

    item.locator(".retry").click()

    expect(item.locator(".two-line")).to_have_text("A fake bank call.")
    expect(error).to_have_count(0)


def test_the_transcript_and_report_boxes_are_named_and_reachable_by_keyboard(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    open_dashboard(page, base_url)
    item = open_history(page)

    for selector, name in ((".transcript", "Transcript"), (".evidence-text", "Scam call report")):
        box = item.locator(selector)
        expect(box).to_have_attribute("tabindex", "0")
        expect(box).to_have_attribute("role", "group")
        expect(box).to_have_attribute("aria-label", name)


def test_the_whole_report_shows_on_a_phone(page, serve):
    backend, base_url = serve()
    call = make_call()
    call["transcript"] += [{"role": "caller", "text": f"Line {n}: tell me the OTP now, sir, or the account closes.",
                            "ts": "2026-12-26T09:30:09.000Z"} for n in range(6)]
    backend.put(call)
    page.set_viewport_size(SMALL_PHONE)
    open_dashboard(page, base_url)

    report = open_history(page).locator(".evidence-text")

    expect(report).to_contain_text("Line 5")
    assert report.evaluate("node => node.scrollHeight <= node.clientHeight + 1")


def test_call_back_is_not_offered_without_a_number(page, serve):
    backend, base_url = serve()
    backend.put(make_call())
    open_dashboard(page, base_url)

    item = open_history(page)

    expect(item.locator(".btn-block")).to_be_visible()
    expect(item.get_by_text("Call back", exact=True)).to_have_count(0)


def test_call_back_dials_the_number_the_call_came_with(page, serve):
    backend, base_url = serve()
    backend.put(make_call(caller_number="+91 98765 43210"))
    open_dashboard(page, base_url)

    link = open_history(page).get_by_role("link", name="Call back")

    expect(link).to_have_attribute("href", "tel:+919876543210")
    assert height_of(link) >= 48


def test_styles_take_colours_and_spacing_from_tokens():
    css = (pathlib.Path(__file__).parents[2] / "web" / "dashboard" / "dashboard.css").read_text(encoding="utf-8")
    rules = re.sub(r"/\*.*?\*/", "", css[css.index("}", css.index(":root")) + 1:], flags=re.S)

    assert re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", rules) == []
    spaced = re.findall(r"(?<![\w-])((?:padding|margin|gap|row-gap|column-gap|border(?:-[a-z]+)*-radius)"
                        r"(?:-[a-z]+)*)\s*:\s*([^;}]+)", rules)
    raw = [(name, value) for name, value in spaced if re.search(r"(?<![\w-])[2-9]px|\d\dpx", value)]
    assert raw == []


def test_text_is_large_enough_to_read(page, serve):
    backend, base_url = serve()
    backend.put(make_call("live", status="live", verdict=None, pending_owner_messages=[{"text": "Wait"}]))
    backend.put(make_call("old"))
    open_dashboard(page, base_url)
    open_history(page)

    assert page.evaluate("parseFloat(getComputedStyle(document.body).fontSize)") >= 16
    small = page.evaluate("""() => [...document.querySelectorAll('body *')]
        .filter((node) => node.checkVisibility() && !node.closest('.visually-hidden, #toast')
            && [...node.childNodes].some((child) => child.nodeType === 3 && child.textContent.trim())
            && parseFloat(getComputedStyle(node).fontSize) < 14)
        .map((node) => `${node.className || node.tagName} ${getComputedStyle(node).fontSize}`)""")
    assert small == []


def test_reading_text_is_body_size(page, serve):
    backend, base_url = serve()
    backend.put(make_call("live", status="live", verdict=None))
    backend.put(make_call("old"))
    open_dashboard(page, base_url)
    open_history(page)
    expect(page.locator(".evidence-text").first).to_be_visible()

    small = page.evaluate("""() => [...document.querySelectorAll(
            '#alert-body, .bubble, .facts, .facts *, .evidence-text, .row-line, .safety')]
        .filter((node) => node.checkVisibility() && parseFloat(getComputedStyle(node).fontSize) < 16)
        .map((node) => `${node.id || node.className || node.tagName} ${getComputedStyle(node).fontSize}`)""")
    assert small == []


def large_text_on_a_small_phone(page, serve):
    backend, base_url = serve()
    backend.put(make_call("old", scam=0.05, verdict="genuine"))
    backend.put(make_call("live", status="live", verdict=None))
    page.set_viewport_size({"width": 320, "height": 568})
    open_dashboard(page, base_url)
    expect(page.locator(".say input")).to_be_visible()
    page.add_style_tag(content="html { font-size: 200% }")


def test_the_history_tag_stays_inside_its_card_at_double_text_size(page, serve):
    large_text_on_a_small_phone(page, serve)
    right = "node => node.getBoundingClientRect().right"

    tag = page.locator("#history .verdict.small").first.evaluate(right)
    assert tag <= page.locator("#history .history-item").first.evaluate(right)


def test_the_message_box_stays_wide_enough_at_double_text_size(page, serve):
    large_text_on_a_small_phone(page, serve)

    assert page.locator(".say input").bounding_box()["width"] >= 150


def test_wrapped_quick_replies_do_not_turn_into_ovals(page, serve):
    large_text_on_a_small_phone(page, serve)

    radius = page.locator(".quick-reply").first.evaluate(
        "node => parseFloat(getComputedStyle(node).borderTopLeftRadius)")
    assert radius <= 24


def test_the_logo_initials_stay_in_their_square_at_double_text_size(page, serve):
    large_text_on_a_small_phone(page, serve)

    assert page.locator(".logo").evaluate(
        "node => node.scrollWidth <= node.clientWidth && node.scrollHeight <= node.clientHeight")


def test_the_locked_screen_has_no_history_heading(page, serve):
    backend, base_url = serve()
    backend.failing["calls"] = 401
    open_dashboard(page, base_url)

    expect(page.locator("#locked")).to_be_visible()
    expect(page.get_by_text("History", exact=True)).to_be_hidden()


def test_the_bigger_text_still_fits_a_small_phone(page, serve):
    backend, base_url = serve()
    backend.put(make_call("live", status="live", verdict=None))
    backend.put(make_call("old", scam=0.1, verdict="genuine"))
    page.set_viewport_size({"width": 320, "height": 568})
    open_dashboard(page, base_url)
    expect(page.locator("#stream")).to_be_visible()
    tag = page.locator("#history .verdict.small")

    lines = tag.evaluate("""node => { const s = getComputedStyle(node);
        return (node.clientHeight - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom)) / parseFloat(s.lineHeight); }""")
    assert lines < 2.5, "the tag takes two lines at most"
    middle = "node => { const box = node.getBoundingClientRect(); return box.top + box.height / 2; }"
    assert page.locator("#stream").evaluate(middle) == pytest.approx(
        page.locator("#status").evaluate(middle), abs=2), "the header chips share one row"
