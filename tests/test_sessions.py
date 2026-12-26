"""Judges share the public link: each visitor sees their own calls, and has their own limits."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from server import security
from server.app import create_app
from server.store import Store
from tests.test_app import WAV, client, fake, say, start  # noqa: F401  (fake and client are fixtures)
from tests.test_events import next_event, serve, subscribed  # noqa: F401  (serve is a fixture)
from tests.test_security import from_ip, make_app  # noqa: F401  (make_app is a fixture)


@pytest.fixture
def stranger(client):
    """A second visitor of the same app."""
    return TestClient(client.app)


# --- Isolation ---------------------------------------------------------------

def test_a_visitor_lists_only_their_own_calls(client, stranger):
    mine = start(client)["call_id"]
    theirs = start(stranger)["call_id"]
    assert [c["call_id"] for c in client.get("/api/calls").json()] == [mine]
    assert [c["call_id"] for c in stranger.get("/api/calls").json()] == [theirs]


def test_the_same_cookie_sees_its_call(client):
    call_id = start(client)["call_id"]
    assert client.get(f"/api/calls/{call_id}").json()["call_id"] == call_id


CALL_ROUTES = [
    ("GET", "", {}),
    ("POST", "/turn", {"files": {"audio": ("a.wav", WAV, "audio/wav")}}),
    ("POST", "/owner_message", {"json": {"text": "hello"}}),
    ("POST", "/end", {}),
    ("POST", "/hangup", {}),
    ("POST", "/summary/retry", {}),
    ("POST", "/briefing", {"json": {"language": "te-IN"}}),
]


@pytest.mark.parametrize("method, suffix, body", CALL_ROUTES)
def test_another_visitors_call_looks_like_no_call_at_all(client, stranger, fake, method, suffix, body):
    call_id = start(client)["call_id"]
    say(client, call_id)
    before = client.get(f"/api/calls/{call_id}").json()
    spent = len(fake.requests)

    refused = stranger.request(method, f"/api/calls/{call_id}{suffix}", **body)
    unknown = stranger.request(method, f"/api/calls/nope{suffix}", **body)

    assert (refused.status_code, refused.json()) == (404, {"detail": "No such call"})
    assert (unknown.status_code, unknown.json()) == (404, {"detail": "No such call"})
    assert len(fake.requests) == spent
    assert client.get(f"/api/calls/{call_id}").json() == before


def test_the_owner_token_does_not_open_other_visitors_calls(make_app):
    app = make_app(HAANJI_OWNER_TOKEN="s3cret")
    call_id = start(TestClient(app))["call_id"]
    owner = {"X-Owner-Token": "s3cret"}
    other = TestClient(app)
    assert other.get("/api/calls", headers=owner).json() == []
    assert other.get(f"/api/calls/{call_id}", headers=owner).status_code == 404


def test_events_carry_only_the_visitors_own_calls(serve):
    url = serve()
    with httpx.Client(base_url=url, timeout=5) as mine, httpx.Client(base_url=url, timeout=5) as theirs:
        mine.get("/api/calls")
        with mine.stream("GET", "/api/events") as response:
            lines = subscribed(response)
            theirs.post("/api/calls")
            call_id = mine.post("/api/calls").json()["call_id"]
            assert next_event(lines)[1]["call_id"] == call_id  # not the stranger's, which was first


def test_the_session_id_is_never_sent_to_anyone(client):
    call_id = start(client)["call_id"]
    assert "session_id" not in client.get(f"/api/calls/{call_id}").json()
    assert "session_id" not in client.get("/api/calls").json()[0]


def test_calls_are_still_their_visitors_after_a_restart(fake, tmp_path):
    def make():
        return TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))

    before = make()
    call_id = start(before)["call_id"]
    after = make()
    after.cookies = before.cookies
    assert after.get(f"/api/calls/{call_id}").status_code == 200
    assert make().get(f"/api/calls/{call_id}").status_code == 404


def test_each_call_records_its_session_in_that_sessions_file(client, tmp_path):
    call_id = start(client)["call_id"]
    [path] = (tmp_path / "data" / "sessions").glob("*.json")
    [stored] = json.loads(path.read_text(encoding="utf-8"))
    assert (stored["call_id"], stored["session_id"]) == (call_id, path.stem)


# --- Pruning -----------------------------------------------------------------

def aged(call_id: str, hours: float) -> dict:
    started = datetime.now(timezone.utc) - timedelta(hours=hours)
    return {"call_id": call_id, "started_at": started.isoformat(), "status": "ended", "transcript": []}


def test_sessions_older_than_a_day_are_pruned_on_startup(tmp_path):
    store = Store(tmp_path)
    store.save(aged("old", 25), session="gone")
    store.save(aged("earlier", 30), session="back")  # an old call in a session still in use
    store.save(aged("new", 1), session="back")
    (tmp_path / "briefings").mkdir()
    (tmp_path / "briefings" / "old.te-IN.wav").write_bytes(b"x")

    store = Store(tmp_path)

    assert store.list("gone") == []
    assert [c["call_id"] for c in store.list("back")] == ["new", "earlier"]
    assert not (tmp_path / "sessions" / "gone.json").exists()
    assert not (tmp_path / "briefings" / "old.te-IN.wav").exists()


def test_past_500_calls_saving_prunes_old_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr("server.store.MAX_CALLS", 2)
    store = Store(tmp_path)
    store.save(aged("old", 25), session="gone")
    store.save(aged("one", 1), session="here")
    assert store.owns("old", "gone")  # nothing is pruned while there is room

    store.save(aged("two", 1), session="here")

    assert not store.owns("old", "gone")
    assert [c["call_id"] for c in store.list("here")] == ["two", "one"]


# --- Limits ------------------------------------------------------------------

def test_two_visitors_behind_one_address_have_their_own_limits(make_app):
    app = make_app(HAANJI_MAX_CALLS_PER_IP_HOUR="1")
    first, second = from_ip(app, "10.0.0.1"), from_ip(app, "10.0.0.1")
    assert [first.post("/api/calls").status_code for _ in range(2)] == [200, 429]
    assert second.post("/api/calls").status_code == 200


def test_dropping_the_cookie_does_not_lift_the_limit_on_an_address(make_app):
    app = make_app(KAVALIS_MAX_CALLS_PER_NETWORK_HOUR="2")
    codes = [from_ip(app, "10.0.0.1").post("/api/calls").status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert from_ip(app, "10.0.0.2").post("/api/calls").status_code == 200


def test_by_default_visitors_at_one_address_share_only_the_daily_cap(make_app):
    app = make_app(HAANJI_MAX_CALLS_PER_DAY="50")
    codes = [from_ip(app, "10.0.0.1").post("/api/calls").status_code for _ in range(50)]
    assert codes == [200] * 50
    refused = from_ip(app, "10.0.0.1").post("/api/calls")
    assert "today" in refused.json()["detail"]


@pytest.mark.parametrize("caps", [
    {"HAANJI_MAX_CALLS_PER_IP_HOUR": "0"},
    {"KAVALIS_MAX_CALLS_PER_NETWORK_HOUR": "0"},
    {"HAANJI_MAX_CALLS_PER_DAY": "0"},
])
def test_a_refusal_says_why_and_suggests_the_scripted_demo(make_app, caps):
    refused = TestClient(make_app(**caps)).post("/api/calls")
    assert refused.status_code == 429
    assert "calls" in refused.json()["detail"]
    assert "?mock=1" in refused.json()["detail"]


# --- Client address behind a proxy -------------------------------------------

def address(chain: str | None, peer: str = "10.0.0.9", trust: bool = True) -> str:
    headers = [(b"x-forwarded-for", chain.encode())] if chain is not None else []
    return security.client_ip({"client": (peer, 1), "headers": headers}, trust)


@pytest.mark.parametrize("chain, expected", [
    ("203.0.113.7", "203.0.113.7"),
    ("1.2.3.4, 93.184.216.34", "93.184.216.34"),  # the left one is whatever the visitor typed
    ("1.2.3.4, 93.184.216.34, 172.70.1.1, 10.1.2.3", "93.184.216.34"),  # Cloudflare, then the host
    ("93.184.216.34, 2606:4700::1", "93.184.216.34"),
    ("2001:4860:4860::8888", "2001:4860:4860::8888"),
    ("192.168.1.20", "192.168.1.20"),  # everything is private: what the proxy itself added
    ("junk", "10.0.0.9"),
    ("", "10.0.0.9"),
    (None, "10.0.0.9"),
])
def test_the_right_most_untrusted_address_is_the_visitor(chain, expected):
    assert address(chain) == expected


def test_forwarded_for_is_ignored_unless_the_proxy_is_trusted():
    assert address("93.184.216.34", trust=False) == "10.0.0.9"


@pytest.mark.parametrize("env, second", [
    ({"KAVALIS_TRUST_PROXY": "1"}, 200),
    ({"KAVALIS_TRUST_PROXY": "0"}, 429),
    ({}, 429),
])
def test_the_limit_follows_forwarded_for_only_when_the_proxy_is_trusted(make_app, env, second):
    app = make_app(KAVALIS_MAX_CALLS_PER_NETWORK_HOUR="1", **env)
    codes = [
        from_ip(app, "10.0.0.9").post("/api/calls", headers={"X-Forwarded-For": ip}).status_code
        for ip in ("93.184.216.34", "93.184.216.35")
    ]
    assert codes == [200, second]


# --- Health ------------------------------------------------------------------

def test_healthz_answers_without_a_token_or_a_key(make_app, monkeypatch):
    client = TestClient(make_app(HAANJI_OWNER_TOKEN="s3cret"))
    monkeypatch.delenv("SARVAM_API_KEY")
    response = client.get("/healthz")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


# --- The voice-note shield is for judges too ---------------------------------

def test_with_a_token_set_the_voice_note_is_public_and_the_call_list_is_not(make_app):
    app = make_app(HAANJI_OWNER_TOKEN="s3cret")
    app.add_api_route("/api/shield/voice-note", lambda: {"ok": True}, methods=["POST"])
    client = TestClient(app)
    assert client.post("/api/shield/voice-note").status_code == 200
    assert client.get("/api/calls").status_code == 401


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/shield/voice-note"),
    ("POST", "/api/shield/voice-note/more"),
    ("POST", "/api/shield/other"),
])
def test_nothing_else_of_the_shield_is_public(make_app, method, path):
    client = TestClient(make_app(HAANJI_OWNER_TOKEN="s3cret"))
    assert client.request(method, path).status_code == 401
