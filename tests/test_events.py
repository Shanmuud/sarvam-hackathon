"""GET /api/events, against a real server: the in-process test client cannot read an endless stream."""
import asyncio
import json
import threading
import time

import httpx
import pytest
import uvicorn

from server import events
from server.app import create_app
from server.store import Store
from tests.test_app import WAV, fake  # noqa: F401  (fake is a fixture)


def until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


@pytest.fixture
def serve(fake, tmp_path, monkeypatch):
    """The app on a real port, built with these environment variables. Returns its address."""
    running = []

    def run(**env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        app = create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web")
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=0, log_level="warning", timeout_graceful_shutdown=1))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        running.append((server, thread))
        until(lambda: server.started)
        return f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"

    yield run
    for server, thread in running:
        server.should_exit = True
        thread.join(10)


def next_event(lines) -> tuple[str, dict]:
    name = data = None
    for text in lines:
        if text.startswith("event: "):
            name = text.removeprefix("event: ")
        elif text.startswith("data: "):
            data = json.loads(text.removeprefix("data: "))
        elif not text and name:
            return name, data
    raise AssertionError("the stream ended")


def subscribed(response):
    lines = response.iter_lines()
    assert next(lines) == ": connected"
    return lines


def test_a_turn_is_pushed_as_it_happens(serve):
    url = serve()
    client = httpx.Client()  # one visitor: the cookie of the first answer goes with the rest
    client.get(f"{url}/api/calls")
    with client.stream("GET", f"{url}/api/events", timeout=5) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = subscribed(response)

        call_id = client.post(f"{url}/api/calls").json()["call_id"]
        name, call = next_event(lines)
        assert (name, call["call_id"], call["status"]) == ("call", call_id, "live")

        client.post(f"{url}/api/calls/{call_id}/turn", files={"audio": ("a.wav", WAV, "audio/wav")})
        seen = [next_event(lines)[1]]
        while len(seen[-1]["transcript"]) < 3:
            seen.append(next_event(lines)[1])

    assert [line["role"] for line in seen[0]["transcript"]] == ["agent", "caller"]
    assert seen[-1]["live_risk"]["scam"] == 0.04
    assert seen[-1] == client.get(f"{url}/api/calls/{call_id}").json()


def test_a_quiet_stream_is_kept_alive(serve, monkeypatch):
    assert events.KEEP_ALIVE == 15
    monkeypatch.setattr(events, "KEEP_ALIVE", 0.05)
    with httpx.stream("GET", f"{serve()}/api/events", timeout=5) as response:
        lines = subscribed(response)
        assert [next(lines) for _ in range(4)] == ["", ": keep-alive", "", ": keep-alive"]


def test_the_stream_takes_the_token_from_the_address_or_the_header(serve):
    url = serve(HAANJI_OWNER_TOKEN="s3cret")
    assert httpx.get(f"{url}/api/events").status_code == 401
    assert httpx.get(f"{url}/api/events?token=wrong").status_code == 401
    with httpx.stream("GET", f"{url}/api/events?token=s3cret", timeout=5) as response:
        subscribed(response)
    with httpx.stream("GET", f"{url}/api/events", headers={"X-Owner-Token": "s3cret"}, timeout=5) as response:
        subscribed(response)


def test_a_reader_that_leaves_is_forgotten(serve, monkeypatch):
    left = threading.Event()
    unsubscribe = Store.unsubscribe

    def watch(store, listener):
        unsubscribe(store, listener)
        left.set()

    monkeypatch.setattr(Store, "unsubscribe", watch)
    with httpx.stream("GET", f"{serve()}/api/events", timeout=5) as response:
        subscribed(response)
    assert left.wait(5)


def test_a_slow_reader_loses_the_oldest_events_not_the_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(events, "BACKLOG", 2)
    store = Store(tmp_path)

    async def read():
        stream = events.stream(store, "me")
        await anext(stream)
        for n in range(5):
            store.save({"call_id": "a", "n": n}, "me")
        await asyncio.sleep(0)
        received = [await anext(stream), await anext(stream)]
        await stream.aclose()
        return [json.loads(text.split("data: ")[1])["n"] for text in received]

    assert asyncio.run(read()) == [3, 4]


def test_a_broken_listener_does_not_stop_a_save(tmp_path):
    store = Store(tmp_path)

    def broken(data):
        raise RuntimeError("Event loop is closed")

    store.subscribe(broken, "me")
    store.save({"call_id": "a"}, "me")
    assert store.get("a") == {"call_id": "a"}
