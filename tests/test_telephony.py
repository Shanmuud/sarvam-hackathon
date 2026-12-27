"""Real phone calls over Twilio. Twilio and Sarvam are both faked: nothing leaves the machine.

Every phone number here is from the 555-01xx range, which is reserved and reaches nobody.
"""
import base64
import hashlib
import hmac
import json
import logging
import re
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

import httpx
import pytest
import requests
from fastapi.testclient import TestClient

from server import agent, security, telephony, voice
from server.app import create_app
from server.store import Store
from tests.test_app import WAV, FakeSarvam, fake  # noqa: F401  (fake is a fixture)
from tests.test_events import next_event, serve, subscribed  # noqa: F401  (serve is a fixture)

AUTH_TOKEN = "test-twilio-auth-token"
ACCOUNT_SID = "AC-not-a-real-account-sid"
OWNER = "test-owner-token"
CALLER = "+15555550142"
BASE = "https://kavalis.example.com"
RECORDING = f"https://api.twilio.com/2010-04-01/Accounts/{ACCOUNT_SID}/Recordings/RE123"
CALL_SID = "CA0123456789abcdef0123456789abcdef"
OWNER_HEADERS = {"X-Owner-Token": OWNER}


class Recording:
    def __init__(self, status_code=200, content=WAV):
        self.status_code = status_code
        self.content = content


class FakeTwilioMedia:
    """Stands in for requests.get, which only fetches recordings."""

    def __init__(self):
        self.requests = []
        self.statuses = []  # one per download, then 200
        self.content = WAV
        self.error = None

    def get(self, url, auth=None, timeout=None):
        self.requests.append((url, auth, timeout))
        if self.error:
            raise self.error
        return Recording(self.statuses.pop(0) if self.statuses else 200, self.content)


@pytest.fixture
def media(monkeypatch):
    media = FakeTwilioMedia()
    monkeypatch.setattr(telephony.requests, "get", media.get)
    monkeypatch.setattr(telephony, "RETRY_PAUSE", 0.01)
    return media


@pytest.fixture
def settings(monkeypatch):
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", AUTH_TOKEN)
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", ACCOUNT_SID)
    monkeypatch.setenv("KAVALIS_OWNER_TOKEN", OWNER)
    monkeypatch.setenv("KAVALIS_PUBLIC_BASE_URL", BASE)
    return monkeypatch


def build(tmp_path):
    return TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))


@pytest.fixture
def client(settings, fake, media, tmp_path):
    return build(tmp_path)


def signed(url: str, params: dict, token: str = AUTH_TOKEN) -> str:
    text = url + "".join(name + params[name] for name in sorted(params))
    return base64.b64encode(hmac.new(token.encode(), text.encode(), hashlib.sha1).digest()).decode()


def twilio(client, url: str, base: str = BASE, signature: str | None = None, headers=None, **params):
    """Post to a webhook the way Twilio does: signed for the public URL, whatever the server sees."""
    if url.startswith("/"):
        url = base + url
    params = {"CallSid": CALL_SID, "From": CALLER, "To": "+15555550100", "AccountSid": ACCOUNT_SID} | params
    parts = urlsplit(url)
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    return client.post(
        target,
        content=urlencode(params),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Twilio-Signature": signature if signature is not None else signed(url, params),
            **(headers or {}),
        },
    )


def twiml(response) -> list[ET.Element]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/xml")
    root = ET.fromstring(response.text)
    assert root.tag == "Response"
    return list(root)


def verbs(response) -> list[str]:
    return [element.tag for element in twiml(response)]


def answer(client, **params):
    """Ring the number. Returns (call_id, the TwiML)."""
    elements = twiml(twilio(client, "/api/telephony/twilio/incoming", **params))
    record = next(e for e in elements if e.tag == "Record")
    return record.get("action").split("call_id=")[1], elements


def speak(client, call_id, recording=RECORDING, **params):
    if recording:
        params = {"RecordingUrl": recording, "RecordingDuration": "3"} | params
    return twilio(client, f"/api/telephony/twilio/turn?call_id={call_id}", **params)


def played(client, response) -> str:
    """What the caller hears: the fake Bulbul puts language and text in the audio."""
    url = next(e for e in twiml(response) if e.tag == "Play").text
    assert url.startswith(BASE + "/api/telephony/audio/")
    audio = client.get(urlsplit(url).path)
    assert audio.status_code == 200
    return audio.content.decode()


def line_of(text: str, language: str = "hi-IN") -> str:
    return f"{language}:{voice.spoken_form(text, language)}"


def stored(client, call_id) -> dict:
    r = client.get(f"/api/calls/{call_id}", headers=OWNER_HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


# --- signature ---------------------------------------------------------------

def test_the_signature_matches_the_one_twilios_own_library_makes():
    # Computed once with twilio.request_validator.RequestValidator; the package is not a dependency.
    params = {
        "CallSid": "CA00000000000000000000000000000000", "From": "+15555550123", "Digits": "",
        "RecordingUrl": "https://api.twilio.com/2010-04-01/Accounts/ACx/Recordings/RE1",
        "To": "+15555550100", "callStatus": "in-progress",
    }
    url = "https://kavalis.example.com/api/telephony/twilio/turn?call_id=abc123"
    assert telephony.signature("test-auth-token", url, list(params.items())) == "6/3GKKFEvQSInjkU+IkFVjPnO+c="


@pytest.mark.parametrize("signature", ["", "wrong", signed(BASE + "/api/telephony/twilio/incoming", {}, "other")])
@pytest.mark.parametrize("path", ["incoming", "turn?call_id=x", "status"])
def test_a_bad_signature_is_refused_before_anything_is_spent(client, fake, media, path, signature):
    r = twilio(client, f"/api/telephony/twilio/{path}", signature=signature, RecordingUrl=RECORDING)
    assert r.status_code == 403
    assert fake.requests == [] and media.requests == []
    assert client.get("/api/calls", headers=OWNER_HEADERS).json() == []


def test_a_signature_for_another_call_id_is_refused(client, fake):
    call_id, _ = answer(client)
    good = signed(f"{BASE}/api/telephony/twilio/turn?call_id={call_id}", {})
    r = client.post("/api/telephony/twilio/turn?call_id=another", content="",
                    headers={"X-Twilio-Signature": good, "Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 403


@pytest.mark.parametrize("public, signed_for, status", [
    (BASE, BASE + ":443", 200),
    (BASE + ":443", BASE, 200),
    (BASE, BASE + ":8443", 403),
], ids=["twilio signs the port", "twilio leaves it out", "another port"])
def test_a_default_port_may_or_may_not_be_signed(settings, fake, media, tmp_path, public, signed_for, status):
    settings.setenv("KAVALIS_PUBLIC_BASE_URL", public)
    r = twilio(build(tmp_path), "/api/telephony/twilio/status", base=signed_for)
    assert r.status_code == status


def test_a_huge_body_is_refused(client):
    r = twilio(client, "/api/telephony/twilio/incoming", Junk="x" * 100_000)
    assert r.status_code == 413


# --- switched off --------------------------------------------------------------

@pytest.mark.parametrize("missing", ["TWILIO_AUTH_TOKEN", "KAVALIS_OWNER_TOKEN"])
@pytest.mark.parametrize("path", ["incoming", "turn?call_id=x", "status"])
def test_without_both_tokens_telephony_is_off(settings, fake, media, tmp_path, missing, path):
    settings.delenv(missing)
    r = twilio(build(tmp_path), f"/api/telephony/twilio/{path}")
    assert r.status_code == 503
    assert fake.requests == []


def test_insecure_mode_takes_unsigned_requests_for_local_testing(settings, fake, media, tmp_path):
    settings.delenv("TWILIO_AUTH_TOKEN")
    settings.setenv("KAVALIS_TELEPHONY_INSECURE", "1")
    client = build(tmp_path)
    assert verbs(twilio(client, "/api/telephony/twilio/incoming", signature="")) == ["Play", "Record", "Redirect"]


def test_insecure_mode_still_needs_an_owner_token(settings, fake, media, tmp_path):
    settings.delenv("KAVALIS_OWNER_TOKEN")
    settings.setenv("KAVALIS_TELEPHONY_INSECURE", "1")
    assert twilio(build(tmp_path), "/api/telephony/twilio/incoming").status_code == 503


def test_the_twilio_settings_are_also_read_from_the_env_file(settings, fake, media, tmp_path):
    settings.delenv("TWILIO_AUTH_TOKEN")
    settings.delenv("TWILIO_ACCOUNT_SID")
    env = tmp_path / "test.env"
    env.write_text(f'TWILIO_ACCOUNT_SID={ACCOUNT_SID}\nTWILIO_AUTH_TOKEN="{AUTH_TOKEN}"\n', encoding="utf-8")
    settings.setattr(telephony, "ENV_FILE", env)
    client = build(tmp_path)
    call_id, _ = answer(client)
    speak(client, call_id)
    assert media.requests[0][1] == (ACCOUNT_SID, AUTH_TOKEN)


# --- answering -----------------------------------------------------------------

def test_an_incoming_call_is_greeted_and_recorded(client, fake):
    call_id, elements = answer(client)
    assert [e.tag for e in elements] == ["Play", "Record", "Redirect"]
    play, record, redirect = elements
    assert play.text.startswith(f"{BASE}/api/telephony/audio/")
    action = f"{BASE}/api/telephony/twilio/turn?call_id={call_id}"
    assert record.attrib == {
        "maxLength": "15", "timeout": "2", "playBeep": "false", "trim": "trim-silence", "action": action,
    }
    # In case Twilio records nothing and goes on to the next verb.
    assert redirect.text == action
    audio = client.get(urlsplit(play.text).path)
    assert audio.headers["content-type"] == "audio/wav"
    assert audio.content.decode() == line_of(agent.GREETING)
    call = stored(client, call_id)
    assert (call["source"], call["status"], call["language"]) == ("phone", "live", "hi-IN")
    assert call["transcript"][0]["text"] == agent.GREETING


def test_behind_a_trusted_proxy_the_links_are_https(settings, fake, media, tmp_path):
    settings.delenv("KAVALIS_PUBLIC_BASE_URL")
    settings.setenv("KAVALIS_TRUST_PROXY", "1")
    client = build(tmp_path)
    r = twilio(client, "/api/telephony/twilio/incoming", base="https://calls.example.com",
               headers={"X-Forwarded-Proto": "https", "Host": "calls.example.com"})
    play, record, redirect = twiml(r)
    for link in (play.text, record.get("action"), redirect.text):
        assert link.startswith("https://calls.example.com/api/telephony/")


def test_forwarded_headers_are_ignored_without_a_trusted_proxy(settings, fake, media, tmp_path):
    settings.delenv("KAVALIS_PUBLIC_BASE_URL")
    client = build(tmp_path)
    r = twilio(client, "/api/telephony/twilio/incoming", base="http://testserver",
               headers={"X-Forwarded-Proto": "https"})
    assert twiml(r)[0].text.startswith("http://testserver/api/telephony/audio/")


def test_only_the_last_four_digits_of_the_callers_number_are_kept(client, tmp_path):
    call_id, _ = answer(client)
    assert stored(client, call_id)["caller_last4"] == "0142"
    for path in (tmp_path / "data").rglob("*.json"):
        assert CALLER[1:] not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("number", ["anonymous", "", "client:ramesh"])
def test_a_withheld_number_leaves_nothing(client, number):
    call_id, _ = answer(client, From=number)
    assert stored(client, call_id)["caller_last4"] == ""


def test_phone_calls_count_against_the_daily_cap(settings, fake, media, tmp_path):
    settings.setenv("KAVALIS_MAX_CALLS_PER_DAY", "2")
    client = build(tmp_path)
    answer(client)
    assert client.post("/api/calls").status_code == 200
    spent = len(fake.requests)
    assert verbs(twilio(client, "/api/telephony/twilio/incoming")) == ["Say", "Hangup"]
    assert len(fake.requests) == spent


def test_the_hourly_cap_of_web_visitors_does_not_hold_phone_calls(settings, fake, media, tmp_path):
    settings.setenv("KAVALIS_MAX_CALLS_PER_IP_HOUR", "1")
    client = build(tmp_path)
    answer(client)
    answer(client)


# --- turns ---------------------------------------------------------------------

def test_two_turns_then_hang_up_when_the_agent_says_goodbye(client, fake, media):
    call_id, _ = answer(client)
    first = speak(client, call_id)
    assert verbs(first) == ["Play", "Record", "Redirect"]
    assert played(client, first) == line_of("जी, किस लिए फ़ोन किया?")
    assert media.requests == [(RECORDING + ".wav", (ACCOUNT_SID, AUTH_TOKEN), 8)]
    assert stored(client, call_id)["status"] == "live"

    fake.reply = {"reply": "धन्यवाद।", "done": True}
    second = speak(client, call_id)
    assert verbs(second) == ["Play", "Hangup"]
    assert played(client, second) == line_of("धन्यवाद।")
    call = stored(client, call_id)
    assert (call["status"], call["summary_status"]) == ("ended", "ready")
    assert [line["role"] for line in call["transcript"]] == ["agent", "caller", "agent", "caller", "agent"]


def test_a_scam_call_is_cut_at_four_turns_and_summarised(client, fake):
    fake.transcript = "आपका खाता बंद होगा, OTP बताइए"
    fake.risk = {"genuine": 0.01, "spam": 0.02, "scam": 0.97}
    fake.flag = "otp"
    call_id, _ = answer(client)
    replies = [verbs(speak(client, call_id)) for _ in range(4)]
    assert replies == [["Play", "Record", "Redirect"]] * 3 + [["Play", "Hangup"]]
    call = stored(client, call_id)
    assert (call["status"], call["summary"]["verdict"]) == ("ended", "scam")
    # Anything Twilio still sends for it just ends the line.
    assert verbs(speak(client, call_id)) == ["Hangup"]


def test_the_owner_hanging_up_is_heard_on_the_line(client, fake):
    call_id, _ = answer(client)
    assert client.post(f"/api/calls/{call_id}/hangup", json={}, headers=OWNER_HEADERS).status_code == 200
    r = speak(client, call_id, recording=None)
    assert verbs(r) == ["Play", "Hangup"]
    assert played(client, r) == line_of(agent.HANGUP_WARNING["hi-IN"])
    assert stored(client, call_id)["ended_by"] == "owner"


@pytest.mark.parametrize(
    "case", ["no recording", "empty file", "too large", "download fails", "zero seconds", "foreign url"])
def test_nothing_recorded_asks_the_caller_to_repeat(client, fake, media, case):
    call_id, _ = answer(client)
    params, recording = {}, RECORDING
    if case == "no recording":
        recording = None
    elif case == "empty file":
        media.content = b""
    elif case == "too large":
        media.content = b"RIFF" + bytes(telephony.MAX_RECORDING_BYTES)
    elif case == "download fails":
        media.error = requests.ConnectionError("boom")
    elif case == "zero seconds":
        params["RecordingDuration"] = "0"
    else:
        recording = "https://attacker.example.com/r"
    r = speak(client, call_id, recording=recording, **params)
    assert verbs(r) == ["Play", "Record", "Redirect"]
    assert played(client, r) == line_of(agent.REPEAT["hi-IN"])
    assert fake.count("/speech-to-text") == 0
    if case in ("no recording", "zero seconds", "foreign url"):
        assert media.requests == []  # and the credentials go nowhere but to Twilio
    assert stored(client, call_id)["status"] == "live"


def test_a_silent_line_is_hung_up_in_the_end(client, fake):
    call_id, _ = answer(client)
    replies = [verbs(speak(client, call_id, recording=None)) for _ in range(12)]
    assert replies[-2:] == [["Play", "Record", "Redirect"], ["Play", "Hangup"]]


def test_a_recording_not_ready_yet_is_asked_for_again(client, fake, media):
    call_id, _ = answer(client)
    media.statuses = [404, 404]
    r = speak(client, call_id)
    assert verbs(r) == ["Play", "Record", "Redirect"]
    assert len(media.requests) == 3
    assert fake.count("/speech-to-text") == 1


def test_the_caller_hanging_up_ends_the_call(client, fake):
    call_id, _ = answer(client)
    assert verbs(speak(client, call_id, Digits="hangup")) == ["Hangup"]
    call = stored(client, call_id)
    assert (call["status"], call["ended_by"], call["summary_status"]) == ("ended", "caller", "ready")
    assert [line["role"] for line in call["transcript"]][:2] == ["agent", "caller"]


@pytest.mark.parametrize("status", ["completed", "no-answer", "canceled", "failed", "busy"])
def test_the_status_callback_ends_a_call_left_open(client, fake, status):
    call_id, _ = answer(client)
    speak(client, call_id)
    r = twilio(client, "/api/telephony/twilio/status", CallStatus=status)
    assert verbs(r) == []
    call = stored(client, call_id)
    assert (call["status"], call["ended_by"], call["summary_status"]) == ("ended", "caller", "ready")


def test_the_status_callback_leaves_a_running_call_alone(client, fake):
    call_id, _ = answer(client)
    twilio(client, "/api/telephony/twilio/status", CallStatus="in-progress")
    twilio(client, "/api/telephony/twilio/status", CallStatus="completed", CallSid="CAsomeoneelse")
    assert stored(client, call_id)["status"] == "live"


def test_the_webhook_cannot_touch_a_web_call(client, fake):
    web = client.post("/api/calls").json()["call_id"]
    spent = len(fake.requests)
    assert verbs(speak(client, web)) == ["Hangup"]
    assert verbs(speak(client, "no-such-call")) == ["Hangup"]
    assert len(fake.requests) == spent


# --- failures ------------------------------------------------------------------

@pytest.mark.parametrize("broken", ["stt_statuses", "chat_status", "tts_status"])
def test_a_sarvam_failure_is_still_valid_twiml(client, fake, broken):
    call_id, _ = answer(client)
    if broken == "stt_statuses":
        fake.stt_statuses = [500] * 5
    else:
        setattr(fake, broken, 500)
    r = speak(client, call_id)
    assert verbs(r) == ["Say", "Hangup"]
    assert "फिर कॉल करें" in r.text
    assert stored(client, call_id)["status"] == "ended"


def test_a_failed_greeting_is_still_valid_twiml(client, fake):
    fake.tts_status = 500
    assert verbs(twilio(client, "/api/telephony/twilio/incoming")) == ["Say", "Hangup"]
    assert client.get("/api/calls", headers=OWNER_HEADERS).json() == []


def test_an_unexpected_error_is_still_valid_twiml(client, fake, monkeypatch):
    call_id, _ = answer(client)

    def explode(*args, **kwargs):
        raise KeyError("surprise")

    monkeypatch.setattr(agent, "respond", explode)
    assert verbs(speak(client, call_id)) == ["Say", "Hangup"]


def test_a_slow_turn_is_given_up_before_twilio_gives_up(client, fake, monkeypatch):
    assert telephony.ANSWER_WITHIN < 15
    monkeypatch.setattr(telephony, "ANSWER_WITHIN", 0.3)
    call_id, _ = answer(client)
    release = threading.Event()
    fake.hooks["/speech-to-text"] = lambda body: release.wait(10)
    timer = threading.Timer(1.0, release.set)
    timer.start()
    try:
        assert verbs(speak(client, call_id)) == ["Say", "Hangup"]
    finally:
        release.set()
        timer.cancel()
    # The turn finishes on its own, then the call is closed.
    assert stored(client, call_id)["status"] == "ended"


# --- audio ---------------------------------------------------------------------

def test_audio_links_cannot_be_guessed(client, fake):
    links = set()
    for _ in range(3):
        _, elements = answer(client)
        token = elements[0].text.rsplit("/", 1)[1]
        assert re.fullmatch(r"[A-Za-z0-9_-]{32,}", token)
        links.add(token)
    assert len(links) == 3
    assert client.get("/api/telephony/audio/" + "a" * 43).status_code == 404


def test_audio_links_expire(client, fake, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(telephony, "now", lambda: clock[0])
    _, elements = answer(client)
    path = urlsplit(elements[0].text).path
    clock[0] += 599
    assert client.get(path).status_code == 200
    clock[0] += 2
    assert client.get(path).status_code == 404


# --- who sees phone calls --------------------------------------------------------

def test_only_these_exact_paths_need_no_owner_token():
    token = "a" * 43
    public = security._is_public
    for path in ("/api/telephony/twilio/incoming", "/api/telephony/twilio/turn", "/api/telephony/twilio/status"):
        assert public("POST", path)
        assert not public("GET", path)
        assert not public("POST", path + "/more")
    assert public("GET", f"/api/telephony/audio/{token}")
    assert not public("GET", f"/api/telephony/audio/{token}/more")
    assert not public("GET", "/api/telephony/audio/")
    assert not public("POST", f"/api/telephony/audio/{token}")
    assert not public("GET", "/api/telephony/calls")


def test_without_the_owner_token_a_phone_call_does_not_exist(client, fake):
    call_id, _ = answer(client)
    assert client.get("/api/calls").status_code == 401
    assert client.get(f"/api/calls/{call_id}").status_code == 401
    assert client.get("/api/events").status_code == 401
    # The two routes a web caller uses need no token, so they must not know the call.
    assert client.post(f"/api/calls/{call_id}/turn", files={"audio": ("a.wav", WAV)}).status_code == 404
    assert client.post(f"/api/calls/{call_id}/end").status_code == 404
    wrong = {"X-Owner-Token": "nope"}
    assert client.post(f"/api/calls/{call_id}/end", headers=wrong).status_code == 404
    assert stored(client, call_id)["status"] == "live"


def test_the_owner_sees_and_runs_phone_calls(client, fake):
    web = client.post("/api/calls").json()["call_id"]
    call_id, _ = answer(client)
    listed = client.get("/api/calls", headers=OWNER_HEADERS).json()
    assert [call["call_id"] for call in listed] == [call_id, web]  # newest first
    assert all("session_id" not in call for call in listed)
    message = {"text": "बाद में फ़ोन करें"}
    assert client.post(f"/api/calls/{call_id}/owner_message", json=message, headers=OWNER_HEADERS).status_code == 200
    speak(client, call_id)
    assert client.post(f"/api/calls/{call_id}/end", headers=OWNER_HEADERS).json()["status"] == "ended"
    assert client.post(f"/api/calls/{call_id}/summary/retry", headers=OWNER_HEADERS).status_code == 200
    assert stored(client, call_id)["summary_status"] == "ready"


def test_the_owners_briefing_works_for_a_phone_call(client, fake, monkeypatch):
    monkeypatch.setattr(voice, "speak", lambda *args, **kwargs: voice.Speech(b"RIFFspoken", "audio/wav", 1))
    call_id, _ = answer(client)
    speak(client, call_id)
    client.post(f"/api/calls/{call_id}/end", headers=OWNER_HEADERS)
    url = f"/api/calls/{call_id}/briefing"
    assert client.post(url, json={"language": "hi-IN"}).status_code == 401
    assert client.post(url, json={"language": "hi-IN"}, headers=OWNER_HEADERS).status_code == 200


def test_phone_calls_stay_hidden_if_the_owner_token_is_later_removed(settings, fake, media, tmp_path):
    client = build(tmp_path)
    call_id, _ = answer(client)
    settings.delenv("KAVALIS_OWNER_TOKEN")
    open_server = build(tmp_path)
    assert open_server.get("/api/calls", headers=OWNER_HEADERS).json() == []
    assert open_server.get(f"/api/calls/{call_id}", headers=OWNER_HEADERS).status_code == 404
    assert open_server.post(f"/api/calls/{call_id}/end").status_code == 404


def test_phone_calls_reach_only_the_owners_event_stream(serve, settings, media):
    url = serve()
    with httpx.Client(base_url=url) as http:
        with http.stream("GET", f"/api/events?token={OWNER}", timeout=5) as response:
            lines = subscribed(response)
            twilio(http, "/api/telephony/twilio/incoming")
            name, call = next_event(lines)
            assert (name, call["source"]) == ("call", "phone")
        assert http.get("/api/events", timeout=5).status_code == 401


def test_calls_of_two_sessions_are_listed_newest_first_after_a_restart(tmp_path):
    store = Store(tmp_path)
    for call_id, session, minutes_ago in (("old", "b", 30), ("new", "a", 10), ("middle", "b", 20)):
        started = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        store.save({"call_id": call_id, "started_at": started.isoformat()}, session)
    assert [call["call_id"] for call in Store(tmp_path).list("a", "b")] == ["new", "middle", "old"]


# --- nothing leaks ---------------------------------------------------------------

def test_the_credentials_and_the_callers_number_are_never_logged_or_answered(client, fake, media, caplog):
    caplog.set_level(logging.DEBUG)
    answers = [twilio(client, "/api/telephony/twilio/incoming")]
    call_id = re.search(r"call_id=(\w+)", answers[0].text).group(1)
    media.error = requests.ConnectionError(f"{RECORDING} {ACCOUNT_SID} {AUTH_TOKEN} {CALLER}")
    answers.append(speak(client, call_id))
    media.error = None
    media.statuses = [401]
    answers.append(speak(client, call_id))
    fake.stt_statuses = [500] * 5
    answers.append(speak(client, call_id))
    answers.append(twilio(client, "/api/telephony/twilio/status", CallStatus="completed"))
    answers.append(twilio(client, "/api/telephony/twilio/incoming", signature="wrong"))
    answers.append(client.get("/api/calls", headers=OWNER_HEADERS))

    said = caplog.text + "".join(r.text + json.dumps(dict(r.headers)) for r in answers)
    assert "recording" in caplog.text.lower()  # the failure was logged, only not what was in it
    for secret in (AUTH_TOKEN, ACCOUNT_SID, CALLER[1:]):
        assert secret not in said


# --- A public demo with a phone line: the site stays open, phone calls stay private -------------

PHONE = "test-phone-token"


@pytest.fixture
def public_site(settings, fake, media, tmp_path):
    """Deployed for judges: no owner token, so nothing is locked; a phone token turns the line on."""
    settings.delenv("KAVALIS_OWNER_TOKEN")
    settings.setenv("KAVALIS_PHONE_TOKEN", PHONE)
    return build(tmp_path)


def test_a_phone_token_alone_turns_the_phone_line_on(public_site):
    call_id, elements = answer(public_site)
    assert "Record" in [e.tag for e in elements]
    assert call_id


def test_a_phone_token_does_not_lock_the_site(public_site):
    assert public_site.get("/api/calls").status_code == 200


def test_only_the_phone_token_shows_phone_calls_on_a_public_site(public_site):
    call_id, _ = answer(public_site)

    assert call_id not in [c["call_id"] for c in public_site.get("/api/calls").json()]
    assert public_site.get(f"/api/calls/{call_id}").status_code == 404
    assert public_site.get(f"/api/calls/{call_id}", headers={"X-Owner-Token": "wrong"}).status_code == 404

    shown = public_site.get("/api/calls", headers={"X-Owner-Token": PHONE}).json()
    assert call_id in [c["call_id"] for c in shown]
    assert public_site.get(f"/api/calls/{call_id}", headers={"X-Owner-Token": PHONE}).status_code == 200


def test_without_any_token_the_phone_line_stays_off(settings, fake, media, tmp_path):
    settings.delenv("KAVALIS_OWNER_TOKEN")
    client = build(tmp_path)
    assert twilio(client, "/api/telephony/twilio/incoming").status_code == 503
