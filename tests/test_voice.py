"""Expressive voice, parent briefing and TTS comparison. Sarvam is faked at requests.post."""
import base64
import importlib.util
import json
from datetime import datetime, timezone

import pytest
import requests
from fastapi.testclient import TestClient

from server import sarvam, sessions, voice
from server.app import create_app
from server.store import Store
from tests.test_app import COOKIE_TOKEN

# Never the real model ID: a failing assertion would print it.
FAKE_MODEL = "fake-expressive-model"
WAV = b"RIFF0000WAVEfake"
MP3 = b"ID3\x04fake-mp3"
TAG_MARKS = ("<happy>", "[SIGH]", "<", "[")


class Response:
    def __init__(self, status_code, body, headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeSarvam:
    def __init__(self):
        self.requests = []
        self.timeouts = []
        self.audio = WAV
        self.tts_status = 200
        self.tts_body = None  # overrides the whole TTS answer
        self.tts_headers = {}
        self.fail_model = None  # TTS requests for this model get a 500

    def post(self, url, headers=None, timeout=None, json=None, **kwargs):
        path = url.removeprefix(sarvam.API)
        assert headers == {"api-subscription-key": "test-key"}
        self.requests.append((path, json))
        self.timeouts.append(timeout)
        if path == "/text-to-speech":
            body = self.tts_body or {"request_id": "req-1", "audios": [base64.b64encode(self.audio).decode()]}
            status = 500 if json["model"] == self.fail_model else self.tts_status
            return Response(status, body, self.tts_headers)
        if path == "/translate":
            return Response(200, {"translated_text": f"{json['target_language_code']} {json['input']}"})
        raise AssertionError(f"unexpected URL {url}")

    def bodies(self, path="/text-to-speech"):
        return [body for p, body in self.requests if p == path]


@pytest.fixture(autouse=True)
def private_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("SARVAM_API_KEY", "test-key")
    monkeypatch.setenv("SARVAM_EXPRESSIVE_TTS_MODEL", FAKE_MODEL)
    monkeypatch.setattr(voice, "ENV_FILE", tmp_path / "no.env")
    monkeypatch.setattr(voice, "LOG_PATH", tmp_path / "logs" / "tts_beta_log.jsonl")


@pytest.fixture
def fake(monkeypatch):
    fake = FakeSarvam()
    monkeypatch.setattr(requests, "post", fake.post)
    return fake


def make_client(tmp_path):
    return TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))


@pytest.fixture
def client(fake, tmp_path):
    return make_client(tmp_path)


def log_entries():
    return [json.loads(line) for line in voice.LOG_PATH.read_text(encoding="utf-8").splitlines()]


# Tone


@pytest.mark.parametrize("risk, tone", [
    (None, "warm"),
    ({}, "warm"),
    ({"genuine": 0.9, "spam": 0.05, "scam": None}, "warm"),
    ({"genuine": 0.66, "spam": 0.0, "scam": 0.34}, "warm"),
    ({"genuine": 0.65, "spam": 0.0, "scam": 0.35}, "cautious"),
    ({"genuine": 0.31, "spam": 0.0, "scam": 0.69}, "cautious"),
    ({"genuine": 0.3, "spam": 0.0, "scam": 0.7}, "firm"),
    ({"genuine": 0.9, "scam": 0.1, "reason": "asked for OTP, PIN or password"}, "firm"),
    ({"genuine": 0.9, "scam": 0.1, "reason": "asked for money"}, "firm"),
    ({"genuine": 0.9, "scam": 0.1, "flag": "threat"}, "firm"),
    ({"genuine": 0.9, "scam": 0.1, "reason": "unverified official claim"}, "warm"),
    ({"genuine": 0.5, "spam": 0.4, "scam": 0.1, "reason": "sales pitch"}, "brisk"),
    ({"genuine": 0.2, "spam": 0.7, "scam": 0.1}, "brisk"),
    ({"genuine": 0.0, "spam": 0.2, "scam": 0.8, "reason": "sales pitch"}, "firm"),
])
def test_tone_for_live_risk(risk, tone):
    assert voice.tone_for(risk) == tone


def test_each_tone_sends_its_own_speaker_pace_pitch_and_loudness(fake):
    for tone in ("warm", "cautious", "firm", "brisk"):
        voice.speak("नमस्ते", "hi-IN", tone)

    bodies = fake.bodies()
    settings = [(b["speaker"], b["pace"], b["pitch"], b["loudness"]) for b in bodies]
    assert len(set(settings)) == 4
    for body in bodies:
        assert body["model"] == "bulbul:v4-flash"
        assert body["language_code"] == "hi-IN"
        assert body["text"] == "नमस्ते"
        assert "target_language_code" not in body


@pytest.mark.parametrize("language, speaker", [
    ("te-IN", "kavitha_te_narration"), ("ta-IN", "gokul_ta_narration"), ("hi-IN", "ritu_hi_customer_warm"),
])
def test_speaker_matches_the_language(fake, language, speaker):
    voice.speak("hello", language, "warm", expressive=True)

    assert fake.bodies()[0]["speaker"] == speaker


# Tags and models


def test_flash_strips_every_tag(fake):
    voice.speak("[SIGH] <happy> Theek hai. </happy> <excited> Bye [LAUGH]", "hi-IN", "warm")

    assert fake.bodies()[0]["text"] == "Theek hai. Bye"


def test_expressive_model_keeps_only_the_known_tags(fake):
    speech = voice.speak(
        "[SIGH] <happy> Theek hai. </happy> <excited> [GASP] Bye [LAUGH]", "hi-IN", "warm", expressive=True
    )

    body = fake.bodies()[0]
    assert body["model"] == FAKE_MODEL
    assert body["text"] == "[SIGH] <happy> Theek hai. Bye [LAUGH]"
    assert set(body) == {"model", "text", "language_code", "speaker"}
    assert fake.timeouts == [90]
    assert (speech.audio, speech.mime) == (WAV, "audio/wav")
    assert speech.ms >= 0


def test_without_a_configured_model_expressive_falls_back_to_flash_and_strips_tags(fake, monkeypatch):
    monkeypatch.delenv("SARVAM_EXPRESSIVE_TTS_MODEL")

    voice.speak("<happy> Theek hai.", "hi-IN", "warm", expressive=True)

    body = fake.bodies()[0]
    assert (body["model"], body["text"]) == ("bulbul:v4-flash", "Theek hai.")


def test_model_is_read_from_the_env_file_when_not_exported(fake, monkeypatch, tmp_path):
    monkeypatch.delenv("SARVAM_EXPRESSIVE_TTS_MODEL")
    env = tmp_path / "dot.env"
    env.write_text(f'SARVAM_EXPRESSIVE_TTS_MODEL="{FAKE_MODEL}"\n', encoding="utf-8")
    monkeypatch.setattr(voice, "ENV_FILE", env)

    voice.speak("hello", "hi-IN", "warm", expressive=True)

    assert fake.bodies()[0]["model"] == FAKE_MODEL


def test_text_is_kept_to_500_characters_at_a_word_boundary(fake):
    voice.speak("word " * 200, "hi-IN", "warm", expressive=True)

    text = fake.bodies()[0]["text"]
    assert 490 <= len(text) <= 500
    assert text.endswith("word")


def test_mp3_answers_are_labelled_as_mp3(fake):
    fake.audio = MP3

    assert voice.speak("hello", "hi-IN", "warm").mime == "audio/mpeg"


def test_warnings_and_request_id_are_logged_without_the_model_id(fake):
    fake.tts_body = {
        "request_id": "req-9", "audios": [base64.b64encode(WAV).decode()],
        "warnings": [f"{FAKE_MODEL} ignored pace"],
    }
    fake.tts_headers = {"x-tts-warnings": f"speaker not tuned for {FAKE_MODEL.upper()}"}

    voice.speak("hello", "hi-IN", "warm", expressive=True)

    entry = log_entries()[0]
    assert entry["request_id"] == "req-9"
    assert "ignored pace" in entry["warnings"][0]
    assert "speaker not tuned" in entry["x_tts_warnings"]
    assert FAKE_MODEL not in voice.LOG_PATH.read_text(encoding="utf-8").lower()


@pytest.mark.parametrize("status, body", [
    (400, {"error": {"message": f"unknown model {FAKE_MODEL}", "request_id": "req-err"}}),
    (200, {"audios": []}),
])
def test_tts_failures_never_carry_the_model_id(fake, status, body):
    fake.tts_status, fake.tts_body = status, body

    with pytest.raises(sarvam.SarvamError) as error:
        voice.speak("hello", "hi-IN", "warm", expressive=True)

    assert FAKE_MODEL not in str(error.value)
    assert FAKE_MODEL not in voice.LOG_PATH.read_text(encoding="utf-8")


def test_network_errors_become_sarvam_errors(monkeypatch):
    def refuse(*args, **kwargs):
        raise requests.Timeout(f"timed out on {FAKE_MODEL}")

    monkeypatch.setattr(requests, "post", refuse)

    with pytest.raises(sarvam.SarvamError) as error:
        voice.speak("hello", "hi-IN", "warm", expressive=True)

    assert FAKE_MODEL not in str(error.value)


# Briefing


def seeded(tmp_path, verdict="genuine", summary=True):
    """A client whose store already holds one ended call."""
    call = {
        "call_id": "abc123", "started_at": datetime.now(timezone.utc).isoformat(), "status": "ended", "language": "hi-IN",
        "transcript": [], "live_risk": None, "pending_owner_messages": [],
        "summary": {
            "who": "Ramesh, the courier. <shout>", "what": "Delivering a parcel.", "verdict": verdict,
            "confidence": {}, "two_line": "Ramesh called.\nParcel.",
        } if summary else None,
    }
    Store(tmp_path / "data").save(call, sessions.session_id(COOKIE_TOKEN))
    client = make_client(tmp_path)
    client.cookies.set(sessions.COOKIE, COOKIE_TOKEN)
    return client, call["call_id"]


def brief(client, call_id, language="te-IN"):
    return client.post(f"/api/calls/{call_id}/briefing", json={"language": language})


def test_briefing_speaks_a_happy_summary_in_the_parents_language(fake, tmp_path):
    r = brief(*seeded(tmp_path))

    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"text", "audio_b64", "mime", "language"}
    assert (body["language"], body["mime"]) == ("te-IN", "audio/wav")
    assert base64.b64decode(body["audio_b64"]) == WAV
    assert "Ramesh" in body["text"] and "parcel" in body["text"]
    assert not any(mark in body["text"] for mark in TAG_MARKS)
    assert [b["target_language_code"] for b in fake.bodies("/translate")] == ["te-IN", "te-IN"]

    spoken = fake.bodies()[0]
    assert spoken["model"] == FAKE_MODEL
    assert spoken["speaker"] == "kavitha_te_narration"
    assert spoken["text"].startswith("<happy> ")
    assert "[SIGH]" not in spoken["text"] and "<shout>" not in spoken["text"]


def test_scam_briefing_sighs_and_then_reassures(fake, tmp_path):
    brief(*seeded(tmp_path, verdict="scam"), "hi-IN")

    text = fake.bodies()[0]["text"]
    assert text.startswith("[SIGH] ")
    assert text.count("<happy> ") == 1
    assert text.index("[SIGH]") < text.index("<happy>")


def test_briefing_is_generated_once_per_language(fake, tmp_path):
    client, call_id = seeded(tmp_path)

    first, second = brief(client, call_id), brief(client, call_id)
    assert first.json() == second.json()
    assert len(fake.bodies()) == 1
    assert len(fake.bodies("/translate")) == 2

    assert brief(client, call_id, "ta-IN").json()["language"] == "ta-IN"
    assert len(fake.bodies()) == 2
    assert set(client.get(f"/api/calls/{call_id}").json()["briefings"]) == {"te-IN", "ta-IN"}


def test_failed_briefing_is_not_cached(fake, tmp_path):
    client, call_id = seeded(tmp_path)
    fake.tts_status = 500

    assert brief(client, call_id).status_code == 502

    fake.tts_status = 200
    assert brief(client, call_id).status_code == 200


def test_briefing_needs_a_summary(fake, tmp_path):
    assert brief(*seeded(tmp_path, summary=False)).status_code == 409
    assert fake.requests == []


def test_briefing_rejects_unknown_calls_and_languages(fake, tmp_path):
    client, call_id = seeded(tmp_path)

    assert brief(client, "nope").status_code == 404
    assert brief(client, call_id, "fr-FR").status_code == 422
    assert fake.requests == []


# Comparison


def compare(client, sample):
    return client.get("/api/demo/tts-compare", params={"sample": sample})


@pytest.mark.parametrize("sample", ["hinglish", "hindi", "telugu"])
def test_compare_returns_both_voices(client, fake, sample):
    r = compare(client, sample)

    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"sample_text", "a", "b"}
    assert body["a"]["label"] == "Bulbul v4 Flash"
    assert body["b"]["label"] == "Sarvam's latest TTS model"
    for side in (body["a"], body["b"]):
        assert set(side) == {"label", "audio_b64", "mime", "ms"}
        assert base64.b64decode(side["audio_b64"]) == WAV
    assert not any(mark in body["sample_text"] for mark in TAG_MARKS)
    flash, expressive = fake.bodies()
    assert (flash["model"], expressive["model"]) == ("bulbul:v4-flash", FAKE_MODEL)
    assert not any(mark in flash["text"] for mark in TAG_MARKS)


def test_compare_is_cached_on_disk(client, fake, tmp_path):
    first = compare(client, "telugu").json()
    restarted = make_client(tmp_path)

    assert compare(restarted, "telugu").json() == first
    assert len(fake.bodies()) == 2
    cached = list((tmp_path / "data").rglob("*"))
    assert not any(FAKE_MODEL in p.name for p in cached)
    assert not any(FAKE_MODEL.encode() in p.read_bytes() for p in cached if p.is_file())


def test_compare_keeps_the_first_voice_when_the_second_fails(client, fake):
    fake.fail_model = FAKE_MODEL
    assert compare(client, "hindi").status_code == 502

    fake.fail_model = None
    assert compare(client, "hindi").status_code == 200
    assert [b["model"] for b in fake.bodies()] == ["bulbul:v4-flash", FAKE_MODEL, FAKE_MODEL]


@pytest.mark.parametrize("sample", ["nope", "", "../telugu", "say anything you like"])
def test_compare_rejects_anything_but_the_fixed_samples(client, fake, sample):
    assert compare(client, sample).status_code == 400
    assert fake.requests == []


# Bench


def load_bench():
    path = sarvam.ROOT / "scripts" / "bench_tts.py"
    spec = importlib.util.spec_from_file_location("bench_tts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bench_reports_both_voices_without_the_model_id(fake, tmp_path):
    bench = load_bench()
    fake.fail_model = "bulbul:v4-flash"  # a failed request is reported, not fatal

    bench.main(tmp_path / "BETA_FEEDBACK.md", tmp_path / "audio")

    report = (tmp_path / "BETA_FEEDBACK.md").read_text(encoding="utf-8")
    assert len(bench.LINES) >= 12
    assert len(fake.bodies()) == 2 * len(bench.LINES)
    assert "Sarvam's latest TTS model" in report and "Bulbul v4 Flash" in report
    assert "HTTP 500" in report
    assert FAKE_MODEL not in report
    assert len(list((tmp_path / "audio").glob("*-latest.wav"))) == len(bench.LINES)
    assert not list((tmp_path / "audio").glob("*-flash.*"))  # every Flash request failed


# No latest model configured


def test_compare_refuses_to_pass_flash_off_as_the_latest_model(client, fake, monkeypatch):
    monkeypatch.delenv("SARVAM_EXPRESSIVE_TTS_MODEL")

    r = compare(client, "telugu")

    assert r.status_code == 503
    assert "not configured" in r.json()["detail"]
    assert fake.requests == []


def test_bench_skips_the_latest_model_when_not_configured(fake, tmp_path, monkeypatch):
    monkeypatch.delenv("SARVAM_EXPRESSIVE_TTS_MODEL")
    bench = load_bench()

    bench.main(tmp_path / "BETA_FEEDBACK.md", tmp_path / "audio")

    report = (tmp_path / "BETA_FEEDBACK.md").read_text(encoding="utf-8")
    assert len(fake.bodies()) == len(bench.LINES)
    assert "not configured" in report
    assert "Sarvam's latest TTS model: median" not in report
    assert len(list((tmp_path / "audio").glob("*-flash.wav"))) == len(bench.LINES)
    assert not list((tmp_path / "audio").glob("*-latest.*"))


@pytest.mark.parametrize("line", [
    f"{voice.MODEL_KEY}={FAKE_MODEL}",
    f"export {voice.MODEL_KEY}={FAKE_MODEL}",
    f"{voice.MODEL_KEY}={FAKE_MODEL}  # early access",
    f"  {voice.MODEL_KEY} = '{FAKE_MODEL}' # early access",
], ids=["plain", "export", "comment", "quoted"])
def test_env_file_forms_are_read_as_the_leak_guard_reads_them(monkeypatch, tmp_path, line):
    monkeypatch.delenv("SARVAM_EXPRESSIVE_TTS_MODEL")
    env = tmp_path / "dot.env"
    env.write_text(line + "\n", encoding="utf-8")
    monkeypatch.setattr(voice, "ENV_FILE", env)

    assert voice.expressive_model() == FAKE_MODEL


# Long translations and stale caches


class LongTranslations(FakeSarvam):
    """Translations of sentences that name the caller come back far too long."""

    def post(self, url, **kwargs):
        response = super().post(url, **kwargs)
        if url.endswith("/translate") and "Ramesh" in kwargs["json"]["input"]:
            return Response(200, {"translated_text": "very long " * 60 + "end"})
        return response


@pytest.mark.parametrize(
    "verdict, ending", [("scam", "you are safe."), ("genuine", "what it was about."), ("spam", "ignore it.")]
)
def test_long_translations_fall_back_to_shorter_whole_sentences(monkeypatch, tmp_path, verdict, ending):
    fake = LongTranslations()
    monkeypatch.setattr(requests, "post", fake.post)

    text = brief(*seeded(tmp_path, verdict=verdict)).json()["text"]

    assert "very long" not in text
    assert text.endswith(ending)
    assert len(fake.bodies()[0]["text"]) <= voice.MAX_CHARS


def test_spam_briefing_says_it_can_be_ignored(fake, tmp_path):
    brief(*seeded(tmp_path, verdict="spam"), "hi-IN")

    text = fake.bodies()[0]["text"]
    assert text.startswith("<happy> ")
    assert "sell or promote" in text and "ignore" in text


def test_briefing_is_remade_when_the_model_changes(fake, tmp_path, monkeypatch):
    client, call_id = seeded(tmp_path)
    monkeypatch.delenv("SARVAM_EXPRESSIVE_TTS_MODEL")
    brief(client, call_id)
    monkeypatch.setenv("SARVAM_EXPRESSIVE_TTS_MODEL", FAKE_MODEL)

    brief(client, call_id)
    brief(client, call_id)

    assert [b["model"] for b in fake.bodies()] == ["bulbul:v4-flash", FAKE_MODEL]
    stored = json.dumps(client.get(f"/api/calls/{call_id}").json())
    assert FAKE_MODEL not in stored


def test_compare_is_remade_when_the_voice_setup_changes(client, fake, monkeypatch):
    compare(client, "telugu")
    monkeypatch.setenv("SARVAM_EXPRESSIVE_TTS_MODEL", "another-fake-model")
    compare(client, "telugu")
    assert [b["model"] for b in fake.bodies()] == ["bulbul:v4-flash", FAKE_MODEL, "another-fake-model"]

    monkeypatch.setitem(voice.LANGUAGE_SPEAKERS["te-IN"], "warm", "tarun_te_narration")
    compare(client, "telugu")
    assert len(fake.bodies()) == 5


def test_cache_names_cannot_be_used_to_guess_the_model(monkeypatch):
    first = voice.setup_key("hi-IN", "warm", True)
    monkeypatch.setenv("SARVAM_API_KEY", "another-key")

    assert voice.setup_key("hi-IN", "warm", True) != first
