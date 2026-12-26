"""Turn speed: work runs side by side, and nothing waits on a Sarvam call it does not need."""
import json
import threading
import time

import pytest

from server import agent, sarvam
from tests.test_app import (  # noqa: F401  (fake and client are fixtures)
    client, end, fake, get_call, pending, say, send, start, system_prompt,
)


class Gate:
    """Holds a fake Sarvam request open until the test lets it go."""

    def __init__(self):
        self.entered, self.opened = threading.Event(), threading.Event()

    def __call__(self, body):
        self.entered.set()
        assert self.opened.wait(5), "the test never opened the gate"


class InBackground(threading.Thread):
    def __init__(self, work):
        super().__init__(daemon=True)
        self.work, self.response = work, None
        self.start()

    def run(self):
        self.response = self.work()


def until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def lines(client, call_id):
    return [(line["role"], line["text"]) for line in get_call(client, call_id)["transcript"]]


def test_the_dashboard_sees_words_and_risk_before_the_reply_is_ready(client, fake):
    call_id = start(client)["call_id"]
    gate = fake.hooks["/v1/chat/completions"] = Gate()
    turn = InBackground(lambda: say(client, call_id))
    assert gate.entered.wait(5)

    assert lines(client, call_id)[-1] == ("caller", fake.transcript)
    until(lambda: get_call(client, call_id)["live_risk"])
    assert turn.is_alive()

    gate.opened.set()
    turn.join(5)
    assert turn.response.status_code == 200
    assert [role for role, _ in lines(client, call_id)] == ["agent", "caller", "agent"]


@pytest.mark.parametrize("path", ["owner_message", "hangup"])
def test_the_owner_is_not_kept_waiting_by_a_slow_turn(client, fake, path):
    with client:  # one event loop for every request, so set-up is not timed
        call_id = start(client)["call_id"]
        gate = fake.hooks["/speech-to-text"] = Gate()
        turn = InBackground(lambda: say(client, call_id))
        assert gate.entered.wait(5)

        took = []
        for _ in range(3):  # the best of three: a busy machine can stall any one request
            began = time.perf_counter()
            r = client.post(f"/api/calls/{call_id}/{path}", json={"text": "Call later"})
            took.append(time.perf_counter() - began)
            assert (r.status_code, turn.is_alive()) == (200, True)
        assert min(took) < 0.05

        gate.opened.set()
        turn.join(5)
        assert turn.response.status_code == 200


def test_a_message_sent_during_a_turn_is_not_lost(client, fake):
    call_id = start(client)["call_id"]
    gate = fake.hooks["/v1/chat/completions"] = Gate()
    turn = InBackground(lambda: say(client, call_id))
    assert gate.entered.wait(5)
    send(client, call_id, "Call later")
    gate.opened.set()
    turn.join(5)

    assert pending(client, call_id) == ["Call later"]
    del fake.hooks["/v1/chat/completions"]
    assert say(client, call_id).json()["reply_text"] == "<hi-IN>Call later"


def test_a_message_sent_during_a_failing_turn_is_kept(client, fake):
    call_id = start(client)["call_id"]
    gate = fake.hooks["/v1/chat/completions"] = Gate()
    fake.chat_status = 500
    turn = InBackground(lambda: say(client, call_id))
    assert gate.entered.wait(5)
    send(client, call_id, "Call later")
    gate.opened.set()
    turn.join(5)

    assert turn.response.status_code == 502
    assert [role for role, _ in lines(client, call_id)] == ["agent"]
    assert pending(client, call_id) == ["Call later"]


def test_hanging_up_during_the_last_turn_still_warns(client, fake):
    fake.reply = {"reply": "धन्यवाद।", "done": True}
    call_id = start(client)["call_id"]
    gate = fake.hooks["/v1/chat/completions"] = Gate()
    turn = InBackground(lambda: say(client, call_id))
    assert gate.entered.wait(5)
    client.post(f"/api/calls/{call_id}/hangup", json={})
    gate.opened.set()
    turn.join(5)

    assert turn.response.json()["reply_text"] == agent.HANGUP_WARNING["hi-IN"]
    assert get_call(client, call_id)["ended_by"] == "owner"


def side_by_side(fake, *paths):
    """Each of these requests waits for the other: run one after another, they fail."""
    barrier = threading.Barrier(2)

    def meet(body):
        barrier.wait(5)

    for path in paths:
        fake.hooks[path] = meet
    return barrier


def test_prism_and_the_reply_run_at_the_same_time(client, fake):
    call_id = start(client)["call_id"]
    barrier = side_by_side(fake, "/v2/systemone", "/v1/chat/completions")
    assert say(client, call_id).status_code == 200
    assert not barrier.broken


def test_prism_and_translate_run_at_the_same_time(client, fake):
    call_id = start(client)["call_id"]
    send(client, call_id, "Call later")
    barrier = side_by_side(fake, "/v2/systemone", "/translate")
    assert say(client, call_id).status_code == 200
    assert not barrier.broken


def test_the_write_up_and_the_verdict_run_at_the_same_time(client, fake):
    call_id = start(client)["call_id"]
    say(client, call_id)
    barrier = side_by_side(fake, "/v2/systemone", "/v1/chat/completions")
    assert end(client, call_id)["summary_status"] == "ready"
    assert not barrier.broken


@pytest.mark.parametrize("heard", [
    "अपना OTP बताइए",
    "మీ ఓటీపీ చెప్పండి",
    "apna UPI PIN daliye",
    "AnyDesk डाउनलोड कीजिए",
    "phone pe *401# dial karo",
    "yeh baat kisi ko mat batana",
    "ఎవరికీ చెప్పకండి",
    "Don't tell anyone about this",
])
def test_a_scam_phrase_makes_the_agent_careful_on_the_same_turn(client, fake, heard):
    fake.transcript, fake.prism_status = heard, 500
    call_id = start(client)["call_id"]
    say(client, call_id)
    assert "verification question" in system_prompt(fake)


@pytest.mark.parametrize("heard", [
    "आपका कूरियर लाया हूँ",
    "What is your PIN code? I have a parcel.",
    "I am spinning the pinwheel",
])
def test_ordinary_words_do_not(client, fake, heard):
    fake.transcript = heard
    call_id = start(client)["call_id"]
    say(client, call_id)
    assert "verification question" not in system_prompt(fake)


def test_saaras_is_told_which_scam_words_to_listen_for(client, fake):
    call_id = start(client)["call_id"]
    say(client, call_id)
    [data] = [data for path, _, _, data in fake.requests if path == "/speech-to-text"]
    terms = json.loads(data["keyterms"])
    assert {"OTP", "AnyDesk"} <= set(terms)
    assert len(terms) <= 50 and all(len(term) <= 64 for term in terms)


def test_live_turns_use_the_conversation_model_and_summaries_do_not(client, fake):
    call_id = start(client)["call_id"]
    say(client, call_id)
    end(client, call_id)
    reply, write_up = fake.bodies("/v1/chat/completions")
    assert reply["model"] == "sarvam-105b-conversations" and "reasoning_effort" not in reply
    assert write_up["model"] == "sarvam-105b"


def test_sarvam_requests_share_one_session(client, fake, monkeypatch):
    def alone(*args, **kwargs):
        raise AssertionError("this request opened its own connection")

    monkeypatch.setattr(sarvam.requests, "post", alone)
    assert say(client, start(client)["call_id"]).status_code == 200


@pytest.mark.parametrize("language, text", [
    ("en-IN", "Please call back in 1 hour."),
    ("te-IN", "దయచేసి తర్వాత కాల్ చేయండి."),
    ("hi-IN", "बाद में कॉल करें।"),
])
def test_a_message_already_in_the_callers_language_is_not_translated(client, fake, language, text):
    fake.language = language
    call_id = start(client)["call_id"]
    send(client, call_id, text)
    assert say(client, call_id).json()["reply_text"] == text
    assert fake.count("/translate") == 0


@pytest.mark.parametrize("language, text", [
    ("te-IN", "Please call back."),
    ("en-IN", "बाद में कॉल करें।"),
    ("mr-IN", "बाद में कॉल करें।"),  # the script alone cannot tell Hindi from Marathi
    ("en-IN", "1234"),
])
def test_other_messages_are_translated(client, fake, language, text):
    fake.language = language
    call_id = start(client)["call_id"]
    send(client, call_id, text)
    say(client, call_id)
    assert fake.count("/translate") == 1
