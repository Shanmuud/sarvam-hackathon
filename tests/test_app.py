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
CALL_KEYS = {"call_id", "started_at", "status", "language", "transcript", "summary"}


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

    def post(self, url, headers=None, timeout=None, json=None, files=None, data=None):
        path = url.removeprefix(sarvam.API)
        assert headers == {"api-subscription-key": "test-key"}
        self.requests.append((path, json, files, data))
        if path == "/text-to-speech":
            audio = f"{json['target_language_code']}:{json['text']}".encode()
            return Response(200, {"audios": [base64.b64encode(audio).decode()]})
        if path == "/speech-to-text":
            status = self.stt_statuses.pop(0) if self.stt_statuses else 200
            return Response(status, {"transcript": self.transcript, "language_code": self.language})
        if path == "/v2/systemone":
            return Response(self.prism_status, {
                "model": "sarvam-prism",
                "answers": {"verdict": {
                    "type": "choice", "choice": "genuine", "confidence": 0.9,
                    "probabilities": {"genuine": 0.9, "spam": 0.06, "scam": 0.04},
                }},
            })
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
