"""The forwarded voice-note shield. Sarvam is faked, nothing leaves the process."""
import base64
import io
import shutil
import subprocess
import wave

import pytest
import requests
from fastapi.testclient import TestClient

from server import sarvam, security, shield, voice
from server.app import create_app

URL = "/api/shield/voice-note"
AUDIO_B64 = base64.b64encode(b"spoken advice").decode()
STILL_CHECK = "No scam signals found. If money is involved, still check by calling them back."
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not on PATH")


def wav(seconds: float, rate: int = 8000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(int(rate * seconds) * 2))
    return out.getvalue()


def encoded(seconds: float, *codec: str) -> bytes:
    """A tone in another container, written to a pipe, so webm gets no duration header (as browsers do)."""
    return subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=duration={seconds}", *codec, "pipe:1"],
        check=True, capture_output=True,
    ).stdout


class Fake:
    """Stands in for Saaras, Prism, Translate and the voice."""

    def __init__(self):
        self.transcript = "Send me the OTP right now."
        self.language = "en-IN"
        self.scores = {"genuine": 0.02, "spam": 0.03, "scam": 0.95}
        self.flag = "otp"
        self.heard: list[bytes] = []
        self.states: list[str] = []
        self.said: list[tuple] = []
        self.translated: list[tuple] = []
        self.failing: set[str] = set()

    def fail(self, name: str):
        if name in self.failing:
            raise sarvam.SarvamError(f"/{name}: HTTP 500: UPSTREAM SECRET TEXT", 500)

    def stt(self, audio):
        self.heard.append(audio)
        self.fail("stt")
        return self.transcript, self.language

    def decide_many(self, state, questions, timeout):
        self.states.append(state)
        self.fail("prism")
        choice = max(self.scores, key=self.scores.get)
        return {"verdict": {"choice": choice, "probabilities": self.scores}, "flag": {"choice": self.flag}}

    def translate(self, text, language):
        self.fail("translate")
        self.translated.append((text, language))
        return f"{language}: {text}"

    def say(self, text, language, *, fixed=False, tone="warm"):
        self.fail("tts")
        self.said.append((text, language, fixed))
        return AUDIO_B64, "audio/mpeg"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the tests must not reach Sarvam")

    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    monkeypatch.setattr(requests, "post", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)


@pytest.fixture
def fake(monkeypatch):
    fake = Fake()
    for name in ("stt", "decide_many", "translate"):
        monkeypatch.setattr(sarvam, name, getattr(fake, name))
    # RIS-25 adds voice.say; the shield is written to its signature.
    monkeypatch.setattr(voice, "say", fake.say, raising=False)
    return fake


@pytest.fixture
def client(fake, tmp_path):
    return TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))


def send(client, audio=None, name="note.wav", **data):
    return client.post(URL, files={"audio": (name, wav(2) if audio is None else audio)}, data=data)


def test_a_31_second_note_is_refused_before_speech_to_text(client, fake):
    response = send(client, wav(31))

    assert response.status_code == 413
    assert "30 seconds" in response.json()["detail"]
    assert fake.heard == []


def test_a_30_second_note_is_accepted_whole(client, fake):
    assert send(client, wav(30)).status_code == 200

    with wave.open(io.BytesIO(fake.heard[0])) as sent:
        assert sent.getnframes() / sent.getframerate() == pytest.approx(30, abs=0.01)


def test_a_scam_transcript_gets_the_scam_verdict_and_fixed_spoken_advice(client, fake):
    body = send(client).json()

    assert body["verdict"] == "scam"
    assert body["transcript"] == "Send me the OTP right now."
    assert body["language"] == "en-IN"
    assert body["risk"] == {"genuine": 0.02, "spam": 0.03, "scam": 0.95, "reason": "asked for OTP, PIN or password"}
    assert body["reason"] == "asked for OTP, PIN or password"
    assert "money or codes" in body["advice"]
    assert (body["audio_b64"], body["mime"]) == (AUDIO_B64, "audio/mpeg")
    assert fake.said == [(body["advice"], "en-IN", True)]
    assert fake.states == ["caller: <caller_utterance>Send me the OTP right now.</caller_utterance>"]


@pytest.mark.parametrize("scam, verdict", [
    (0.7, "scam"), (0.69, "suspicious"), (0.35, "suspicious"), (0.34, "no_signals"),
])
def test_the_verdict_follows_the_live_risk_thresholds(client, fake, scam, verdict):
    fake.scores = {"genuine": round(1 - scam, 2), "spam": 0.0, "scam": scam}

    assert send(client).json()["verdict"] == verdict


def test_a_neutral_note_says_to_still_check(client, fake):
    fake.transcript = "Amma, I will be home by eight."
    fake.scores, fake.flag = {"genuine": 0.97, "spam": 0.02, "scam": 0.01}, "none"

    body = send(client).json()

    assert body["verdict"] == "no_signals"
    assert body["advice"] == STILL_CHECK
    assert fake.said == [(STILL_CHECK, "en-IN", True)]


def test_a_scam_verdict_never_reports_no_warning_signs_as_its_reason(client, fake):
    fake.flag = "none"

    assert send(client).json()["reason"] == "sounds like a scam attempt"


@pytest.mark.parametrize("language, script", [("hi-IN", "पैसा"), ("te-IN", "డబ్బు")])
def test_the_advice_is_in_the_notes_language(client, fake, language, script):
    fake.language = language

    body = send(client).json()

    assert body["language"] == language
    assert script in body["advice"]
    assert fake.translated == []


def test_the_chosen_language_wins_over_the_detected_one(client, fake):
    body = send(client, language="hi-IN").json()

    assert body["language"] == "hi-IN"
    assert "पैसा" in body["advice"]


def test_other_languages_are_translated(client, fake):
    fake.language = "ta-IN"

    body = send(client).json()

    assert body["language"] == "ta-IN"
    assert body["advice"].startswith("ta-IN: ")
    assert fake.said[0][1] == "ta-IN"


def test_advice_falls_back_to_english_when_it_cannot_be_translated(client, fake):
    fake.language, fake.failing = "ta-IN", {"translate"}

    body = send(client).json()

    assert body["language"] == "en-IN"
    assert "money or codes" in body["advice"]


def test_an_unknown_language_is_refused(client, fake):
    assert send(client, language="fr-FR").status_code == 400
    assert fake.heard == []


@pytest.mark.parametrize("data", [
    b"%PDF-1.7 not audio at all",
    b"#EXTM3U\n#EXT-X-TARGETDURATION:10\nfile:///etc/passwd\n",
    b"OggS but the rest is junk",
])
def test_an_unsupported_or_broken_file_is_400(client, fake, data):
    response = send(client, data, name="note.ogg")

    assert response.status_code == 400
    assert "voice note" in response.json()["detail"]
    assert fake.heard == []


def test_an_empty_file_is_400(client, fake):
    assert send(client, b"").status_code == 400


def test_a_file_over_the_byte_limit_is_413(client, fake, monkeypatch):
    monkeypatch.setattr(shield, "MAX_BYTES", 1000)

    assert send(client, wav(2)).status_code == 413
    assert fake.heard == []


@needs_ffmpeg
@pytest.mark.parametrize("codec", [
    ("-c:a", "libopus", "-f", "ogg"),
    ("-c:a", "libopus", "-f", "webm"),
    ("-c:a", "libmp3lame", "-f", "mp3"),
    ("-c:a", "aac", "-movflags", "frag_keyframe+empty_moov", "-f", "ipod"),
], ids=["opus", "webm", "mp3", "m4a"])
def test_each_whatsapp_format_is_measured_and_sent_as_wav(client, fake, codec):
    assert send(client, encoded(3, *codec)).status_code == 200
    assert fake.heard[0][:4] == b"RIFF"

    assert send(client, encoded(31, *codec)).status_code == 413
    assert len(fake.heard) == 1


def test_without_ffmpeg_a_wav_is_measured_from_its_header(client, fake, monkeypatch):
    monkeypatch.setattr(shield.shutil, "which", lambda name: None)

    assert send(client, wav(31)).status_code == 413
    assert send(client, wav(2)).status_code == 200


def test_without_ffmpeg_a_note_that_cannot_be_measured_is_never_sent(client, fake, monkeypatch):
    monkeypatch.setattr(shield.shutil, "which", lambda name: None)

    assert send(client, b"OggS" + bytes(100)).status_code == 503
    assert fake.heard == []


def test_a_note_with_no_words_gets_no_verdict(client, fake):
    fake.transcript = ""

    response = send(client)

    assert response.status_code == 422
    assert fake.states == [] and fake.said == []


@pytest.mark.parametrize("failing", ["stt", "prism", "tts"])
def test_a_sarvam_failure_is_502_without_upstream_text(client, fake, failing):
    fake.failing = {failing}

    response = send(client)

    assert response.status_code == 502
    assert "UPSTREAM" not in response.text
    assert response.json()["detail"].startswith("Sarvam request failed")


def test_before_voice_say_exists_the_advice_is_spoken_by_tts(client, fake, monkeypatch, tmp_path):
    spoken = []
    monkeypatch.delattr(voice, "say", raising=False)
    monkeypatch.setattr(sarvam, "tts", lambda text, language, cache_dir: spoken.append((text, language)) or AUDIO_B64)

    body = send(client).json()

    assert (body["audio_b64"], body["mime"]) == (AUDIO_B64, "audio/wav")
    assert spoken == [(body["advice"], "en-IN")]


def test_checks_are_rate_limited_per_address(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("HAANJI_MAX_CALLS_PER_IP_HOUR", "2")
    client = TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))

    # A note that is refused costs nothing, so it does not count.
    assert send(client, wav(31)).status_code == 413
    assert [send(client).status_code for _ in range(3)] == [200, 200, 429]
    assert "voice note" in send(client).json()["detail"]
    assert len(fake.heard) == 2

    monkeypatch.setattr(security, "now", lambda: 10**11)
    assert send(client).status_code == 200


def test_one_visitor_using_up_their_checks_does_not_stop_another(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("KAVALIS_MAX_CALLS_PER_IP_HOUR", "1")
    app = create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web")
    first, second = TestClient(app), TestClient(app)

    assert [send(first).status_code for _ in range(2)] == [200, 429]
    assert send(second).status_code == 200


def test_one_network_is_capped_whatever_its_cookies(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("KAVALIS_MAX_CALLS_PER_NETWORK_HOUR", "2")
    app = create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web")

    assert [send(TestClient(app)).status_code for _ in range(3)] == [200, 200, 429]


def test_checks_are_rate_limited_per_day(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("HAANJI_MAX_CALLS_PER_DAY", "1")
    client = TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))

    assert [send(client).status_code for _ in range(2)] == [200, 429]


def test_nothing_from_the_note_is_stored_or_logged(client, fake, tmp_path, caplog):
    caplog.set_level("DEBUG")

    assert send(client).status_code == 200

    assert [p for p in (tmp_path / "data").rglob("*") if p.is_file()] == []
    assert fake.transcript not in caplog.text
    assert client.get("/api/calls").json() == []


def test_the_shield_page_and_its_landing_link_are_served(tmp_path):
    client = TestClient(create_app(data_dir=tmp_path))

    assert 'href="/shield/"' in client.get("/").text
    page = client.get("/shield/")
    assert page.status_code == 200
    assert "Kavalis" in page.text
    for url in ("/demo/tokens.css", "/shield/shield.css", "/shield/shield.js"):
        assert client.get(url).status_code == 200, url
