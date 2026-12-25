"""API tests. Every Sarvam HTTP call is faked at requests.post; no key or network needed."""
import base64
import json

import pytest
import requests
from fastapi.testclient import TestClient

from server import agent, sarvam
from server.app import create_app

WAV = b"RIFF0000WAVEfake"
WEBM = b"\x1a\x45\xdf\xa3fake-webm"
CALL_KEYS = {
    "call_id", "started_at", "status", "language", "transcript", "summary",
    "live_risk", "pending_owner_messages",
}


class Response:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeSarvam:
    """Stands in for requests.post. Change the attributes to steer a test."""

    def __init__(self):
        self.requests = []
        self.transcript = "मैं रमेश, कूरियर लाया हूँ"
        self.language = "hi-IN"
        self.reply = {"reply": "जी, किस लिए फ़ोन किया?", "done": False}
        self.prism_status = 200
        self.chat_status = 200
        self.stt_statuses = []
        self.tts_status = 200
        self.translate_status = 200
        self.risk = {"genuine": 0.9, "spam": 0.06, "scam": 0.04}
        self.flag = "none"
        self.prism_body = None  # overrides the whole Prism answer

    def post(self, url, headers=None, timeout=None, json=None, files=None, data=None):
        path = url.removeprefix(sarvam.API)
        assert headers == {"api-subscription-key": "test-key"}
        self.requests.append((path, json, files, data))
        if path == "/text-to-speech":
            audio = f"{json['target_language_code']}:{json['text']}".encode()
            return Response(self.tts_status, {"audios": [base64.b64encode(audio).decode()]})
        if path == "/translate":
            translated = f"<{json['target_language_code']}>{json['input']}"
            return Response(self.translate_status, {"translated_text": translated})
        if path == "/speech-to-text":
            status = self.stt_statuses.pop(0) if self.stt_statuses else 200
            return Response(status, {"transcript": self.transcript, "language_code": self.language})
        if path == "/v2/systemone":
            if self.prism_body is not None:
                return Response(self.prism_status, self.prism_body)
            answers = {"verdict": {
                "type": "choice",
                "choice": max(self.risk, key=self.risk.get),
                "probabilities": self.risk,
            }}
            if "flag" in json["questions"]:
                answers["flag"] = {"type": "choice", "choice": self.flag}
            return Response(self.prism_status, {"model": "sarvam-prism", "answers": answers})
        if path == "/v1/chat/completions":
            system = json["messages"][0]["content"]
            if "You summarise" in system:
                content = {"who": "Ramesh", "what": "Courier delivery", "two_line": "Ramesh called.\nHe has a courier."}
            elif system.startswith("You are Haan Ji"):
                content = self.reply
            else:  # verdict fallback
                content = {"verdict": "scam", "confidence": {"genuine": 1, "spam": 1, "scam": 2}}
            text = content if isinstance(content, str) else _dumps(content)
            return Response(self.chat_status, {"choices": [{"message": {"content": text}}]})
        raise AssertionError(f"unexpected URL {url}")

    def count(self, path):
        return sum(1 for request in self.requests if request[0] == path)

    def bodies(self, path):
        return [body for p, body, _, _ in self.requests if p == path]


def _dumps(value):
    return "```json\n" + json.dumps(value, ensure_ascii=False) + "\n```"


@pytest.fixture
def fake(monkeypatch):
    fake = FakeSarvam()
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    monkeypatch.setattr(requests, "post", fake.post)
    return fake


@pytest.fixture
def client(fake, tmp_path):
    return TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))


def start(client):
    r = client.post("/api/calls")
    assert r.status_code == 200
    return r.json()


def say(client, call_id, audio=WAV):
    return client.post(f"/api/calls/{call_id}/turn", files={"audio": ("a.wav", audio, "audio/wav")})


def test_start_greets_and_caches_tts(client, fake):
    first, second = start(client), start(client)
    assert set(first) == {"call_id", "reply_text", "reply_audio_b64", "language"}
    assert first["reply_text"] == "Haan ji, kaun bol raha hai?"
    assert first["language"] == "hi-IN"
    assert base64.b64decode(first["reply_audio_b64"]).decode() == "hi-IN:Haan ji, kaun bol raha hai?"
    assert first["call_id"] != second["call_id"]
    assert fake.count("/text-to-speech") == 1


def test_turn_then_end(client, fake):
    call_id = start(client)["call_id"]
    fake.language = "te-IN"
    body = say(client, call_id).json()
    assert set(body) == {"caller_text", "language", "reply_text", "reply_audio_b64", "done"}
    assert body["caller_text"] == fake.transcript
    assert body["language"] == "te-IN"
    assert body["done"] is False

    call = client.post(f"/api/calls/{call_id}/end").json()
    assert set(call) == CALL_KEYS
    assert call["status"] == "ended"
    assert call["language"] == "te-IN"
    assert [line["role"] for line in call["transcript"]] == ["agent", "caller", "agent"]
    assert all(set(line) == {"role", "text", "ts"} for line in call["transcript"])
    assert call["summary"] == {
        "who": "Ramesh",
        "what": "Courier delivery",
        "verdict": "genuine",
        "confidence": {"genuine": 0.9, "spam": 0.06, "scam": 0.04},
        "two_line": "Ramesh called.\nHe has a courier.",
    }
    assert client.get(f"/api/calls/{call_id}").json() == call

    spent = len(fake.requests)
    assert client.post(f"/api/calls/{call_id}/end").json() == call
    assert len(fake.requests) == spent
    assert say(client, call_id).status_code == 409


def test_prism_failure_falls_back_to_chat(client, fake):
    fake.prism_status = 500
    call_id = start(client)["call_id"]
    say(client, call_id)
    summary = client.post(f"/api/calls/{call_id}/end").json()["summary"]
    assert summary["verdict"] == "scam"
    assert summary["confidence"] == {"genuine": 0.25, "spam": 0.25, "scam": 0.5}


def test_done_ends_and_summarises_the_call(client, fake):
    fake.reply = {"reply": "धन्यवाद।", "done": True}
    call_id = start(client)["call_id"]
    assert say(client, call_id).json()["done"] is True
    call = client.get(f"/api/calls/{call_id}").json()
    assert call["status"] == "ended"
    assert call["summary"]["verdict"] == "genuine"


def test_done_call_is_ended_before_the_summary_is_written(client, fake, monkeypatch):
    fake.reply = {"reply": "धन्यवाद।", "done": True}
    call_id = start(client)["call_id"]
    seen = []
    monkeypatch.setattr(agent, "summarise", lambda transcript: seen.append(client.get(f"/api/calls/{call_id}").json()))
    say(client, call_id)
    assert seen[0]["status"] == "ended" and seen[0]["summary"] is None


def test_fourth_turn_is_always_the_last(client, fake):
    call_id = start(client)["call_id"]
    assert [say(client, call_id).json()["done"] for _ in range(4)] == [False, False, False, True]
    assert say(client, call_id).status_code == 409


def test_silence_asks_again_without_chat(client, fake):
    fake.transcript, fake.language = "", None
    call_id = start(client)["call_id"]
    body = say(client, call_id).json()
    assert body["caller_text"] == "" and body["language"] == "hi-IN" and body["done"] is False
    call = client.post(f"/api/calls/{call_id}/end").json()
    assert call["summary"] is None
    assert fake.count("/v1/chat/completions") == 0


def test_rejected_webm_is_retried_as_wav(client, fake, monkeypatch):
    monkeypatch.setattr(sarvam, "_to_wav", lambda audio: WAV)
    fake.stt_statuses = [400]
    call_id = start(client)["call_id"]
    assert say(client, call_id, WEBM).status_code == 200
    sent = [files["file"][2] for path, _, files, _ in fake.requests if path == "/speech-to-text"]
    assert sent == ["audio/webm", "audio/wav"]


def test_sarvam_failure_is_502_and_the_turn_can_be_retried(client, fake):
    call_id = start(client)["call_id"]
    fake.chat_status = 500
    r = say(client, call_id)
    assert r.status_code == 502
    assert "test-key" not in r.text
    assert len(client.get(f"/api/calls/{call_id}").json()["transcript"]) == 1
    fake.chat_status = 200
    assert say(client, call_id).status_code == 200


def test_failed_summary_is_retried_on_next_end(client, fake):
    call_id = start(client)["call_id"]
    say(client, call_id)
    fake.chat_status = 500
    call = client.post(f"/api/calls/{call_id}/end").json()
    assert call["status"] == "ended" and call["summary"] is None
    fake.chat_status = 200
    assert client.post(f"/api/calls/{call_id}/end").json()["summary"]["who"] == "Ramesh"


def test_list_is_newest_first_and_survives_restart(client, fake, tmp_path):
    ids = [start(client)["call_id"] for _ in range(3)]
    assert [c["call_id"] for c in client.get("/api/calls").json()] == ids[::-1]
    restarted = TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))
    assert [c["call_id"] for c in restarted.get("/api/calls").json()] == ids[::-1]


def test_bad_requests(client, fake):
    assert client.get("/api/calls/nope").status_code == 404
    assert client.post("/api/calls/nope/end").status_code == 404
    assert say(client, "nope").status_code == 404
    call_id = start(client)["call_id"]
    assert say(client, call_id, b"").status_code == 400


def test_static_pages_and_cors(fake, tmp_path):
    web = tmp_path / "web"
    for page in ("caller", "dashboard"):
        (web / page).mkdir(parents=True)
        (web / page / "index.html").write_text(f"<h1>{page}</h1>", encoding="utf-8")
    client = TestClient(create_app(data_dir=tmp_path / "data", web_dir=web))
    assert "caller" in client.get("/caller").text
    assert "dashboard" in client.get("/dashboard").text
    assert client.get("/api/calls").json() == []
    r = client.get("/api/calls", headers={"Origin": "http://elsewhere.test"})
    assert r.headers["access-control-allow-origin"] == "*"


def get_call(client, call_id):
    return client.get(f"/api/calls/{call_id}").json()


def send(client, call_id, text):
    return client.post(f"/api/calls/{call_id}/owner_message", json={"text": text})


def pending(client, call_id):
    return [message["text"] for message in get_call(client, call_id)["pending_owner_messages"]]


def test_live_risk_follows_each_turn(client, fake):
    call_id = start(client)["call_id"]
    assert get_call(client, call_id)["live_risk"] is None

    say(client, call_id)
    assert get_call(client, call_id)["live_risk"] == {
        "genuine": 0.9, "spam": 0.06, "scam": 0.04, "reason": "no warning signs",
    }

    fake.risk, fake.flag = {"genuine": 0.05, "spam": 0.05, "scam": 0.9}, "otp"
    say(client, call_id)
    assert get_call(client, call_id)["live_risk"] == {
        "genuine": 0.05, "spam": 0.05, "scam": 0.9, "reason": "asked for OTP, PIN or password",
    }
    assert fake.count("/v2/systemone") == 2


@pytest.mark.parametrize("status, body", [
    (500, None),
    (200, {"answers": {}}),
    (200, {"answers": {"verdict": "scam"}}),
    (200, {"answers": {"verdict": {"choice": "scam", "probabilities": {}}}}),
])
def test_prism_failure_keeps_the_last_live_risk(client, fake, status, body):
    call_id = start(client)["call_id"]
    say(client, call_id)
    before = get_call(client, call_id)["live_risk"]
    fake.prism_status, fake.prism_body = status, body
    assert say(client, call_id).status_code == 200
    assert get_call(client, call_id)["live_risk"] == before


def test_silent_turn_does_not_call_prism(client, fake):
    fake.transcript = ""
    call_id = start(client)["call_id"]
    say(client, call_id)
    assert fake.count("/v2/systemone") == 0
    assert get_call(client, call_id)["live_risk"] is None


def test_risky_call_makes_the_agent_verify(client, fake):
    call_id = start(client)["call_id"]
    say(client, call_id)
    assert "verification question" not in fake.bodies("/v1/chat/completions")[-1]["messages"][0]["content"]

    fake.risk, fake.flag = {"genuine": 0.4, "spam": 0.1, "scam": 0.5}, "money"
    say(client, call_id)
    system = fake.bodies("/v1/chat/completions")[-1]["messages"][0]["content"]
    assert "verification question" in system and "asked for money" in system


def test_owner_message_is_translated_and_spoken_on_the_next_turn(client, fake):
    fake.language = "te-IN"
    call_id = start(client)["call_id"]
    queued = send(client, call_id, "  Call back in 1 hour  ")
    assert queued.status_code == 200
    assert [m["text"] for m in queued.json()["pending_owner_messages"]] == ["Call back in 1 hour"]

    chats = fake.count("/v1/chat/completions")
    body = say(client, call_id).json()
    assert body["reply_text"] == "<te-IN>Call back in 1 hour"
    assert base64.b64decode(body["reply_audio_b64"]).decode() == "te-IN:<te-IN>Call back in 1 hour"
    assert body["done"] is False
    assert fake.count("/v1/chat/completions") == chats
    assert fake.bodies("/translate")[-1]["target_language_code"] == "te-IN"

    call = get_call(client, call_id)
    assert [line["role"] for line in call["transcript"]] == ["agent", "caller", "owner", "agent"]
    assert call["transcript"][2]["text"] == "Call back in 1 hour"
    assert call["transcript"][3]["text"] == "<te-IN>Call back in 1 hour"
    assert call["pending_owner_messages"] == []

    assert say(client, call_id).json()["reply_text"] == fake.reply["reply"]
    assert fake.count("/translate") == 1
    history = fake.bodies("/v1/chat/completions")[-1]["messages"][1:]
    assert [m["role"] for m in history] == ["assistant", "user", "assistant", "user"]


def test_queued_owner_messages_are_delivered_together(client, fake):
    call_id = start(client)["call_id"]
    send(client, call_id, "One")
    send(client, call_id, "Two")
    assert say(client, call_id).json()["reply_text"] == "<hi-IN>One <hi-IN>Two"
    assert [line["role"] for line in get_call(client, call_id)["transcript"]] == [
        "agent", "caller", "owner", "owner", "agent",
    ]


def test_owner_message_is_delivered_on_a_silent_turn(client, fake):
    fake.transcript, fake.language = "", None
    call_id = start(client)["call_id"]
    send(client, call_id, "Hold on")
    assert say(client, call_id).json()["reply_text"] == "<hi-IN>Hold on"
    assert pending(client, call_id) == []


def test_owner_message_on_the_last_turn_also_says_goodbye(client, fake):
    call_id = start(client)["call_id"]
    for _ in range(3):
        say(client, call_id)
    send(client, call_id, "Leave it with the guard")
    body = say(client, call_id).json()
    assert body["done"] is True
    assert body["reply_text"] == f"<hi-IN>Leave it with the guard {agent.GOODBYE['hi-IN']}"


def test_failed_translation_keeps_the_message_for_the_next_turn(client, fake):
    call_id = start(client)["call_id"]
    send(client, call_id, "Call later")
    fake.translate_status = 500
    body = say(client, call_id).json()
    assert body["reply_text"] == fake.reply["reply"]
    assert pending(client, call_id) == ["Call later"]

    fake.translate_status = 200
    assert say(client, call_id).json()["reply_text"] == "<hi-IN>Call later"
    assert pending(client, call_id) == []


def test_failed_turn_keeps_the_owner_message(client, fake):
    call_id = start(client)["call_id"]
    send(client, call_id, "Call later")
    fake.tts_status = 500
    assert say(client, call_id).status_code == 502
    assert pending(client, call_id) == ["Call later"]


def test_owner_lines_are_summarised_but_not_judged(client, fake):
    call_id = start(client)["call_id"]
    send(client, call_id, "Not interested")
    say(client, call_id)
    client.post(f"/api/calls/{call_id}/end")
    assert all("owner:" not in body["state"] for body in fake.bodies("/v2/systemone"))
    write_up = [b for b in fake.bodies("/v1/chat/completions") if "You summarise" in b["messages"][0]["content"]]
    assert "owner: Not interested" in write_up[-1]["messages"][1]["content"]


def test_owner_message_errors(client, fake):
    assert send(client, "nope", "hello").status_code == 404
    call_id = start(client)["call_id"]
    assert send(client, call_id, "   ").status_code == 400
    assert send(client, call_id, "x" * 501).status_code == 422
    assert [send(client, call_id, "hi").status_code for _ in range(4)] == [200, 200, 200, 429]
    client.post(f"/api/calls/{call_id}/end")
    assert send(client, call_id, "hi").status_code == 409


def system_prompt(fake):
    """The prompt behind the agent's latest reply."""
    prompts = [body["messages"][0]["content"] for body in fake.bodies("/v1/chat/completions")]
    return [prompt for prompt in prompts if prompt.startswith("You are Haan Ji")][-1]


def scam_score(scam):
    return {"genuine": round(1 - scam, 2), "spam": 0.0, "scam": scam}


@pytest.mark.parametrize("scores, verifies", [
    ([0.5], True),           # high from the first turn
    ([0.04, 0.3], True),     # a jump that is still under the threshold
    ([0.2, 0.3], False),     # creeping up, still low
])
def test_verification_starts_on_a_high_or_jumping_score(client, fake, scores, verifies):
    call_id = start(client)["call_id"]
    for scam in scores:
        fake.risk = scam_score(scam)
        say(client, call_id)
    assert ("verification question" in system_prompt(fake)) is verifies


def test_last_turn_closes_even_on_a_risky_call(client, fake):
    fake.risk = scam_score(0.9)
    call_id = start(client)["call_id"]
    for _ in range(4):
        say(client, call_id)
    assert "This is the last turn" in system_prompt(fake)
    assert "verification question" not in system_prompt(fake)


def test_missing_prism_flag_leaves_the_reason_empty(client, fake):
    fake.prism_body = {"answers": {"verdict": {"choice": "scam", "probabilities": scam_score(0.9)}}}
    call_id = start(client)["call_id"]
    say(client, call_id)
    assert get_call(client, call_id)["live_risk"]["reason"] == ""
    assert "possible scam" in system_prompt(fake)
