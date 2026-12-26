"""Who may call the API, how often, and owner messages that cannot be delivered."""
import pytest
from fastapi.testclient import TestClient

from server import agent, security
from server.app import create_app
from tests.test_app import (  # noqa: F401  (fake and client are fixtures)
    client, fake, get_call, pending, say, send, start,
)

ORIGIN = "http://family.test"


@pytest.fixture
def make_app(fake, tmp_path, monkeypatch):
    """An app built with these environment variables set."""
    def make(**env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        return create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web")

    return make


def from_ip(app, ip):
    """A client whose requests arrive from this address."""
    async def shim(scope, receive, send):
        await app({**scope, "client": (ip, 5000)}, receive, send)

    return TestClient(shim)


# --- CORS --------------------------------------------------------------------

def test_no_cors_headers_unless_origins_are_configured(make_app):
    client = TestClient(make_app())
    r = client.get("/api/calls", headers={"Origin": ORIGIN})
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers
    preflight = client.options(
        "/api/calls", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"}
    )
    assert "access-control-allow-origin" not in preflight.headers


def test_cors_allows_only_the_configured_origins(make_app):
    client = TestClient(make_app(HAANJI_ALLOWED_ORIGINS=f" {ORIGIN} , http://other.test/"))
    for origin in (ORIGIN, "http://other.test"):
        r = client.get("/api/calls", headers={"Origin": origin})
        assert r.headers["access-control-allow-origin"] == origin
    r = client.get("/api/calls", headers={"Origin": "http://elsewhere.test"})
    assert "access-control-allow-origin" not in r.headers


def test_preflight_and_refusals_carry_cors_headers_when_a_token_is_set(make_app):
    client = TestClient(make_app(HAANJI_ALLOWED_ORIGINS=ORIGIN, HAANJI_OWNER_TOKEN="s3cret"))
    preflight = client.options("/api/calls", headers={
        "Origin": ORIGIN,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "X-Owner-Token",
    })
    assert preflight.status_code == 200
    refused = client.get("/api/calls", headers={"Origin": ORIGIN})
    assert refused.status_code == 401
    assert refused.headers["access-control-allow-origin"] == ORIGIN


# --- Owner token -------------------------------------------------------------

OWNER_ROUTES = [
    ("GET", "/api/calls"),
    ("GET", "/api/calls/abc"),
    ("POST", "/api/calls/abc/owner_message"),
    ("POST", "/api/calls/abc/anything-new"),
    ("GET", "/api/calls/abc/turn"),
    ("GET", "/api/events"),
    ("GET", "/api/demo"),
]


@pytest.mark.parametrize("method, path", OWNER_ROUTES)
def test_owner_routes_need_the_token_when_it_is_set(make_app, method, path):
    client = TestClient(make_app(HAANJI_OWNER_TOKEN="s3cret"))
    for headers in ({}, {"X-Owner-Token": "wrong"}, {"X-Owner-Token": "é".encode("latin-1")}):
        r = client.request(method, path, headers=headers)
        assert r.status_code == 401, headers


def test_a_route_added_later_is_protected_too(make_app):
    app = make_app(HAANJI_OWNER_TOKEN="s3cret")
    app.add_api_route("/api/later", lambda: {"ok": True})
    client = TestClient(app)
    assert client.get("/api/later").status_code == 401
    assert client.get("/api/later", headers={"X-Owner-Token": "s3cret"}).json() == {"ok": True}


def test_the_header_opens_owner_routes(make_app):
    client = TestClient(make_app(HAANJI_OWNER_TOKEN="s3cret"))
    call_id = start(client)["call_id"]
    owner = {"X-Owner-Token": "s3cret"}
    assert [c["call_id"] for c in client.get("/api/calls", headers=owner).json()] == [call_id]
    r = client.post(f"/api/calls/{call_id}/owner_message", json={"text": "hi"}, headers=owner)
    assert r.status_code == 200


def test_the_caller_and_the_demo_need_no_token(make_app):
    app = make_app(HAANJI_OWNER_TOKEN="s3cret")
    app.add_api_route("/api/demo/sample", lambda: {"ok": True})
    client = TestClient(app)
    call_id = start(client)["call_id"]
    assert say(client, call_id).status_code == 200
    assert client.post(f"/api/calls/{call_id}/end").status_code == 200
    assert client.get("/api/demo/sample").status_code == 200


def test_the_token_is_not_accepted_in_the_address_of_ordinary_routes(make_app):
    client = TestClient(make_app(HAANJI_OWNER_TOKEN="s3cret"))
    assert client.get("/api/calls?token=s3cret").status_code == 401


def test_the_token_is_enforced_behind_a_path_prefix(make_app):
    client = TestClient(make_app(HAANJI_OWNER_TOKEN="s3cret"), root_path="/haanji")
    assert client.get("/haanji/api/calls").status_code == 401


def test_without_a_token_everything_is_open(make_app):
    client = TestClient(make_app())
    assert client.get("/api/calls").status_code == 200


# --- Credit caps -------------------------------------------------------------

def test_calls_per_address_are_capped_per_hour(make_app, fake, monkeypatch):
    app = make_app(HAANJI_MAX_CALLS_PER_IP_HOUR="2")
    clock = [1_000_000.0]
    monkeypatch.setattr(security, "now", lambda: clock[0])
    caller = from_ip(app, "10.0.0.1")
    assert [caller.post("/api/calls").status_code for _ in range(2)] == [200, 200]

    spent = len(fake.requests)
    r = caller.post("/api/calls")
    assert r.status_code == 429
    assert "try again" in r.json()["detail"].lower()
    assert len(fake.requests) == spent
    assert from_ip(app, "10.0.0.2").post("/api/calls").status_code == 200

    clock[0] += 3601
    assert caller.post("/api/calls").status_code == 200


def test_ten_calls_per_address_per_hour_by_default(make_app):
    client = TestClient(make_app())
    assert [client.post("/api/calls").status_code for _ in range(11)] == [200] * 10 + [429]


def test_calls_are_capped_per_day_across_addresses_and_restarts(make_app):
    app = make_app(HAANJI_MAX_CALLS_PER_DAY="2")
    for ip in ("10.0.0.1", "10.0.0.2"):
        assert from_ip(app, ip).post("/api/calls").status_code == 200
    r = from_ip(app, "10.0.0.3").post("/api/calls")
    assert r.status_code == 429
    assert "today" in r.json()["detail"]

    restarted = make_app()
    assert from_ip(restarted, "10.0.0.4").post("/api/calls").status_code == 429


def test_the_daily_cap_defaults_to_150(make_app):
    app = make_app()
    codes = [from_ip(app, f"10.0.{n // 10}.1").post("/api/calls").status_code for n in range(151)]
    assert codes == [200] * 150 + [429]


# --- Owner messages that cannot be delivered ---------------------------------

def owner_lines(client, call_id):
    return [
        (line["text"], line.get("failed", False))
        for line in get_call(client, call_id)["transcript"] if line["role"] == "owner"
    ]


@pytest.mark.parametrize("broken", ["translate", "speak"])
def test_a_stuck_owner_message_is_given_up_after_two_retries(client, fake, broken):
    if broken == "translate":
        fake.translate_status = 500
    else:
        fake.unspeakable = "Call later"
    call_id = start(client)["call_id"]
    send(client, call_id, "Call later")

    for _ in range(2):
        assert say(client, call_id).status_code == 200
        assert pending(client, call_id) == ["Call later"]
    assert say(client, call_id).status_code == 200

    assert pending(client, call_id) == []
    assert owner_lines(client, call_id) == [("Call later", True)]
    assert [line["role"] for line in get_call(client, call_id)["transcript"]][-2:] == ["owner", "agent"]


def test_a_message_behind_a_stuck_one_is_still_delivered(client, fake):
    fake.unspeakable = "Unspeakable"
    call_id = start(client)["call_id"]
    send(client, call_id, "Unspeakable")
    send(client, call_id, "Call later")

    replies = [say(client, call_id).json()["reply_text"] for _ in range(4)]

    assert replies[-1].startswith("<hi-IN>Call later")
    assert pending(client, call_id) == []
    assert owner_lines(client, call_id) == [("Unspeakable", True), ("Call later", False)]


def test_an_undelivered_message_is_left_out_of_the_summary(client, fake):
    fake.translate_status = 500
    call_id = start(client)["call_id"]
    send(client, call_id, "Secret plan")
    for _ in range(3):
        say(client, call_id)
    client.post(f"/api/calls/{call_id}/end")
    sent = [
        body["messages"][1]["content"] for body in fake.bodies("/v1/chat/completions")
        if "You summarise" in body["messages"][0]["content"]
    ]
    assert sent and "Secret plan" not in sent[-1]


# --- What the public routes give away ----------------------------------------

def test_ending_a_call_tells_a_caller_nothing_the_owner_owns(make_app):
    client = TestClient(make_app(HAANJI_OWNER_TOKEN="s3cret"))
    owner = {"X-Owner-Token": "s3cret"}
    call_id = start(client)["call_id"]
    say(client, call_id)
    client.post(f"/api/calls/{call_id}/owner_message", json={"text": "PRIVATE note"}, headers=owner)

    for headers in ({}, {"X-Owner-Token": "wrong"}):
        r = client.post(f"/api/calls/{call_id}/end", headers=headers)
        assert r.json() == {"call_id": call_id, "status": "ended"}
    full = client.post(f"/api/calls/{call_id}/end", headers=owner).json()
    assert full["summary"]["who"] == "Ramesh" and full["pending_owner_messages"]


def test_without_a_token_ending_a_call_still_returns_it(client, fake):
    call_id = start(client)["call_id"]
    assert client.post(f"/api/calls/{call_id}/end").json()["transcript"]


# --- One call cannot spend without limit -------------------------------------

def test_a_call_of_silent_turns_is_ended(client, fake):
    fake.transcript, fake.language = "", None
    call_id = start(client)["call_id"]
    bodies = [say(client, call_id).json() for _ in range(12)]

    assert [body["done"] for body in bodies] == [False] * 11 + [True]
    assert bodies[-1]["reply_text"] == agent.GOODBYE["hi-IN"]
    assert say(client, call_id).status_code == 409
    assert fake.count("/speech-to-text") == 12
    assert get_call(client, call_id)["status"] == "ended"


def test_failed_turns_count_towards_the_limit_too(client, fake):
    call_id = start(client)["call_id"]
    fake.tts_status = 500
    assert [say(client, call_id).status_code for _ in range(12)] == [502] * 12

    fake.tts_status = 200
    spent = len(fake.requests)
    body = say(client, call_id).json()
    assert (body["done"], body["reply_text"]) == (True, agent.GOODBYE["hi-IN"])
    paid_for = {path for path, *_ in fake.requests[spent:]}
    assert "/speech-to-text" not in paid_for
    assert get_call(client, call_id)["status"] == "ended"


def test_a_caller_cannot_retry_a_failed_summary_for_ever(client, fake):
    call_id = start(client)["call_id"]
    say(client, call_id)
    fake.chat_status = 500

    def write_ups():
        return sum("You summarise" in b["messages"][0]["content"] for b in fake.bodies("/v1/chat/completions"))

    for _ in range(8):
        assert client.post(f"/api/calls/{call_id}/end").status_code == 200
    assert write_ups() == 3

    fake.chat_status = 200  # the owner may still ask again
    assert client.post(f"/api/calls/{call_id}/summary/retry").json()["summary_status"] == "ready"
