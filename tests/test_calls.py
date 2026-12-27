"""How a call ends: summary status, retrying a summary, and the owner hanging up."""
import base64
import json

import pytest
from fastapi.testclient import TestClient

from server import agent
from server.app import create_app
from tests.test_app import seed_own_calls, visitor
from tests.test_app import (  # noqa: F401  (fake and client are fixtures)
    client, end, fake, get_call, say, send, start,
)

DONE = {"reply": "धन्यवाद।", "done": True}


def hang_up(client, call_id):
    return client.post(f"/api/calls/{call_id}/hangup", json={})


def retry(client, call_id):
    return client.post(f"/api/calls/{call_id}/summary/retry")


def spoken(body):
    return base64.b64decode(body["reply_audio_b64"]).decode()


# --- summary_status ----------------------------------------------------------

def test_a_new_call_has_a_pending_summary_and_nobody_ended_it(client, fake):
    call = get_call(client, start(client)["call_id"])
    assert (call["summary_status"], call["ended_by"]) == ("pending", None)


def test_the_summary_is_pending_while_being_written_then_ready(client, fake, monkeypatch):
    call_id = start(client)["call_id"]
    say(client, call_id)
    seen = []
    summarise = agent.summarise

    def watch(transcript):
        seen.append(get_call(client, call_id))
        return summarise(transcript)

    monkeypatch.setattr(agent, "summarise", watch)
    call = end(client, call_id)
    assert (seen[0]["status"], seen[0]["summary_status"]) == ("ended", "pending")
    assert call["summary_status"] == "ready"


def test_a_call_with_no_speech_has_an_empty_summary(client, fake):
    fake.transcript = ""
    call_id = start(client)["call_id"]
    say(client, call_id)
    assert end(client, call_id)["summary_status"] == "empty"
    spent = len(fake.requests)
    assert retry(client, call_id).json()["summary_status"] == "empty"
    assert len(fake.requests) == spent


def test_a_failed_summary_says_so_and_can_be_retried(client, fake):
    call_id = start(client)["call_id"]
    say(client, call_id)
    fake.chat_status = 500
    assert end(client, call_id)["summary_status"] == "failed"

    fake.chat_status = 200
    r = retry(client, call_id)
    assert r.status_code == 200
    assert (r.json()["summary_status"], r.json()["summary"]["who"]) == ("ready", "Ramesh")
    spent = len(fake.requests)
    assert retry(client, call_id).json() == r.json()
    assert len(fake.requests) == spent


@pytest.mark.parametrize("ended_by_agent", [True, False], ids=["done", "end"])
def test_an_unexpected_error_while_summarising_is_failed_not_pending(client, fake, monkeypatch, ended_by_agent):
    def explode(transcript):
        raise KeyError("surprise")

    monkeypatch.setattr(agent, "summarise", explode)
    if ended_by_agent:
        fake.reply = DONE
    call_id = start(client)["call_id"]
    assert say(client, call_id).status_code == 200
    if not ended_by_agent:
        assert end(client, call_id)["summary_status"] == "failed"
    assert get_call(client, call_id)["summary_status"] == "failed"


def test_retry_refuses_a_live_or_unknown_call(client, fake):
    assert retry(client, "nope").status_code == 404
    call_id = start(client)["call_id"]
    assert retry(client, call_id).status_code == 409
    assert get_call(client, call_id)["status"] == "live"


def test_a_summary_interrupted_by_a_restart_is_not_left_pending(fake, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    heard = [{"role": "caller", "text": "hello", "ts": "2026-12-26T00:00:00.000Z"}]
    summary = {"who": "a", "what": "b", "verdict": "spam", "confidence": {}, "two_line": "c"}
    calls = [
        {"call_id": "interrupted", "status": "ended", "summary_status": "pending",
         "ended_by": "caller", "transcript": heard, "summary": None},
        {"call_id": "old-summarised", "status": "ended", "transcript": heard, "summary": summary},
        {"call_id": "old-silent", "status": "ended", "transcript": [], "summary": None},
        {"call_id": "old-live", "status": "live", "transcript": [], "summary": None},
    ]
    seed_own_calls(data, json.dumps(calls))
    client = visitor(create_app(data_dir=data, web_dir=tmp_path / "web"))

    seen = {c["call_id"]: (c["summary_status"], c["ended_by"]) for c in client.get("/api/calls").json()}
    assert seen == {
        "interrupted": ("failed", "caller"),
        "old-summarised": ("ready", None),
        "old-silent": ("empty", None),
        "old-live": ("pending", None),
    }


# --- Who ended it ------------------------------------------------------------

def test_the_caller_ending_the_call_is_recorded(client, fake):
    call_id = start(client)["call_id"]
    assert end(client, call_id)["ended_by"] == "caller"


def test_an_agent_goodbye_is_nobodys_hang_up(client, fake):
    fake.reply = DONE
    call_id = start(client)["call_id"]
    say(client, call_id)
    # The caller page always posts /end after the goodbye.
    assert end(client, call_id)["ended_by"] is None


# --- Owner hang-up -----------------------------------------------------------

@pytest.mark.parametrize("language", ["hi-IN", "te-IN", "ta-IN", "en-IN"])
def test_hang_up_warns_the_caller_in_their_language_and_ends_the_call(client, fake, language):
    fake.language = language
    call_id = start(client)["call_id"]
    say(client, call_id)

    r = hang_up(client, call_id)
    assert r.status_code == 200
    assert (r.json()["call_id"], r.json()["status"]) == (call_id, "live")

    chats = fake.count("/v1/chat/completions")
    body = say(client, call_id).json()
    assert body["done"] is True
    assert body["reply_text"] == agent.HANGUP_WARNING[language]
    assert spoken(body) == f"{language}:{agent.HANGUP_WARNING[language]}"
    # Only the summary's chat requests; none to compose the reply.
    prompts = [b["messages"][0]["content"] for b in fake.bodies("/v1/chat/completions")[chats:]]
    assert not [p for p in prompts if p.startswith("You are Kavalis")]

    call = get_call(client, call_id)
    assert (call["status"], call["ended_by"], call["summary_status"]) == ("ended", "owner", "ready")
    assert call["transcript"][-1]["text"] == agent.HANGUP_WARNING[language]
    assert say(client, call_id).status_code == 409


def test_hang_up_translates_the_warning_for_other_languages(client, fake):
    fake.language = "kn-IN"
    call_id = start(client)["call_id"]
    hang_up(client, call_id)
    assert say(client, call_id).json()["reply_text"] == f"<kn-IN>{agent.HANGUP_WARNING['en-IN']}"


def test_hang_up_still_warns_if_translate_is_down(client, fake):
    fake.language, fake.translate_status = "kn-IN", 500  # sarvam.translate raises SarvamError
    call_id = start(client)["call_id"]
    hang_up(client, call_id)

    r = say(client, call_id)

    assert r.status_code == 200
    body = r.json()
    assert (body["reply_text"], body["done"]) == (agent.HANGUP_WARNING["en-IN"], True)
    assert spoken(body) == f"kn-IN:{agent.HANGUP_WARNING['en-IN']}"
    assert fake.count("/translate") == 1
    call = get_call(client, call_id)
    assert (call["status"], call["ended_by"]) == ("ended", "owner")
    assert call["transcript"][-1]["text"] == agent.HANGUP_WARNING["en-IN"]


def test_hang_up_beats_a_waiting_owner_message_and_a_silent_turn(client, fake):
    fake.transcript = ""
    call_id = start(client)["call_id"]
    send(client, call_id, "Hold on")
    hang_up(client, call_id)
    assert say(client, call_id).json()["reply_text"] == agent.HANGUP_WARNING["hi-IN"]
    assert [m["text"] for m in get_call(client, call_id)["pending_owner_messages"]] == ["Hold on"]


def test_hang_up_refuses_an_ended_or_unknown_call(client, fake):
    assert hang_up(client, "nope").status_code == 404
    call_id = start(client)["call_id"]
    end(client, call_id)
    assert hang_up(client, call_id).status_code == 409


# --- Caching -----------------------------------------------------------------

def test_call_data_is_never_cached(client, fake):
    call_id = start(client)["call_id"]
    for path in ("/api/calls", f"/api/calls/{call_id}", "/api/calls/nope"):
        assert client.get(path).headers["cache-control"] == "no-store", path
    assert "cache-control" not in client.post(f"/api/calls/{call_id}/end").headers
