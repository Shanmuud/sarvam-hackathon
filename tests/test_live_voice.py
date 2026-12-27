"""KAVALIS_LIVE_VOICE: which model speaks a call, in one female voice per language. Sarvam is faked."""
import base64
import json

import pytest
import requests

from server import agent, sarvam, voice
from tests.test_voice import FAKE_MODEL, FakeSarvam, private_settings  # noqa: F401  (autouse fixture)

FLASH = "bulbul:v4-flash"
RITU, KAVITHA = "ritu_hi_customer_warm", "kavitha_te_conversation"
TONES = ("warm", "cautious", "firm", "brisk")


class Voices(FakeSarvam):
    """Each clip says what made it, so a reused clip gives itself away."""

    def post(self, url, headers=None, timeout=None, json=None, **kwargs):
        self.audio = "|".join(["RIFF", json["model"], json["speaker"]]).encode()
        return super().post(url, headers=headers, timeout=timeout, json=json, **kwargs)


def made_by(spoken):
    """(model, speaker) of the clip say() returned."""
    return tuple(base64.b64decode(spoken[0]).decode().split("|")[1:])


@pytest.fixture
def fake(monkeypatch):
    fake = Voices()
    monkeypatch.setattr(requests, "post", fake.post)
    return fake


@pytest.fixture(autouse=True)
def cache(monkeypatch, tmp_path):
    monkeypatch.setattr(voice, "CACHE_DIR", tmp_path / "tts")
    return tmp_path / "tts"


@pytest.fixture
def live(monkeypatch):
    def set_mode(mode):
        monkeypatch.setenv("KAVALIS_LIVE_VOICE", mode)

    return set_mode


# Which model


@pytest.mark.parametrize("mode", [None, "", "flsh", "v3"])
@pytest.mark.parametrize("fixed", [True, False])
def test_without_the_setting_every_line_is_bulbul_v3(fake, live, mode, fixed):
    if mode is not None:
        live(mode)

    assert made_by(voice.say("नमस्ते", "hi-IN", fixed=fixed)) == ("bulbul:v3", "ishita")


@pytest.mark.parametrize("mode, fixed, model", [
    ("flash", True, FLASH),
    ("flash", False, FLASH),
    ("expressive", True, FAKE_MODEL),
    ("expressive", False, FLASH),
    (" Flash ", True, FLASH),
])
def test_each_mode_picks_the_model_for_fixed_and_live_lines(fake, live, mode, fixed, model):
    live(mode)

    assert made_by(voice.say("नमस्ते", "hi-IN", fixed=fixed)) == (model, RITU)


@pytest.mark.parametrize("status", [400, 500])
def test_a_fixed_line_falls_back_to_flash_when_the_latest_model_fails(fake, live, status, caplog):
    live("expressive")
    fake.fail_model = FAKE_MODEL

    assert made_by(voice.say("नमस्ते", "hi-IN", fixed=True)) == (FLASH, RITU)
    assert [body["model"] for body in fake.bodies()] == [FAKE_MODEL, FLASH]
    assert FAKE_MODEL not in caplog.text


def test_a_fixed_line_falls_back_to_flash_on_any_error(fake, live, monkeypatch, caplog):
    live("expressive")

    def post(url, **kwargs):
        if kwargs["json"]["model"] == FAKE_MODEL:
            raise RuntimeError(f"boom in {FAKE_MODEL}")
        return fake.post(url, **kwargs)

    monkeypatch.setattr(requests, "post", post)

    assert made_by(voice.say("नमस्ते", "hi-IN", fixed=True)) == (FLASH, RITU)
    assert FAKE_MODEL not in caplog.text


def test_the_latest_model_is_not_waited_on_for_long(fake, live):
    live("expressive")

    voice.say("नमस्ते", "hi-IN", fixed=True)
    voice.say("जी", "hi-IN")

    assert fake.timeouts == [voice.EXPRESSIVE_TIMEOUT, voice.FLASH_TIMEOUT]
    assert max(fake.timeouts) <= 30


def test_when_flash_fails_too_the_error_is_a_sarvam_error(fake, live):
    live("expressive")
    fake.tts_status = 500

    with pytest.raises(sarvam.SarvamError) as error:
        voice.say("नमस्ते", "hi-IN", fixed=True)

    assert FAKE_MODEL not in str(error.value)


# One woman per language


@pytest.mark.parametrize("language, speaker", [
    ("hi-IN", RITU), ("te-IN", KAVITHA), ("ta-IN", RITU), ("en-IN", RITU),
])
@pytest.mark.parametrize("mode, fixed", [("flash", False), ("expressive", True)])
def test_one_speaker_per_language_whatever_the_tone(fake, live, language, speaker, mode, fixed):
    live(mode)

    for tone in TONES:
        voice.say("hello", language, fixed=fixed, tone=tone)

    assert [body["speaker"] for body in fake.bodies()] == [speaker] * len(fake.bodies())


def test_tone_changes_only_pace_pitch_and_loudness_on_flash(fake, live):
    live("flash")

    for tone in TONES:
        voice.say("hello", "hi-IN", tone=tone)

    bodies = fake.bodies()
    assert len({(b["pace"], b["pitch"], b["loudness"]) for b in bodies}) == 4
    assert len({(b["model"], b["speaker"], b["language_code"], b["text"]) for b in bodies}) == 1


@pytest.mark.parametrize("language", agent.LANGUAGES)
def test_every_language_of_a_call_has_a_speaker(fake, live, language):
    live("flash")

    voice.say("hello", language)

    assert fake.bodies()[0]["speaker"] in (RITU, KAVITHA)


# What is sent


def test_flash_is_given_the_hindi_name_as_it_should_sound(fake, live):
    live("flash")

    voice.say("Main Kavalis se bol rahi hoon.", "hi-IN")

    assert fake.bodies()[0]["text"] == "Main कवालिस se bol rahi hoon."


def test_a_long_relayed_message_is_not_cut(fake, live):
    live("flash")
    message = "कल फ़ोन कीजिए। " * 100

    voice.say(message, "hi-IN")

    assert fake.bodies()[0]["text"] == message.strip()


# Cache


def test_a_line_is_spoken_once(fake, live):
    live("flash")

    first, second = voice.say("नमस्ते", "hi-IN"), voice.say("नमस्ते", "hi-IN")

    assert first == second == (first[0], "audio/wav")
    assert len(fake.bodies()) == 1


def test_switching_the_mode_never_serves_another_models_clip(fake, live, monkeypatch):
    models = []
    for mode in ("", "flash", "expressive", "", "flash", "expressive"):
        live(mode)
        models.append(made_by(voice.say("नमस्ते", "hi-IN", fixed=True))[0])

    assert models == ["bulbul:v3", FLASH, FAKE_MODEL] * 2
    assert len(fake.bodies()) == 3
    monkeypatch.setenv(voice.MODEL_KEY, "another-fake-model")
    assert made_by(voice.say("नमस्ते", "hi-IN", fixed=True))[0] == "another-fake-model"


def test_another_speaker_language_or_tone_is_another_clip(fake, live, monkeypatch):
    live("flash")
    voice.say("hello", "hi-IN")
    voice.say("hello", "en-IN")
    voice.say("hello", "hi-IN", tone="firm")
    monkeypatch.setitem(voice.SPEAKERS, "hi-IN", "priya_hi_recovery")

    assert made_by(voice.say("hello", "hi-IN"))[1] == "priya_hi_recovery"
    assert len(fake.bodies()) == 4


def test_a_fallback_clip_is_not_kept_as_the_latest_models(fake, live):
    live("expressive")
    fake.fail_model = FAKE_MODEL
    voice.say("नमस्ते", "hi-IN", fixed=True)
    fake.fail_model = None

    assert made_by(voice.say("नमस्ते", "hi-IN", fixed=True))[0] == FAKE_MODEL


def test_cache_file_names_do_not_name_the_model(fake, live, cache):
    live("expressive")

    voice.say("नमस्ते", "hi-IN", fixed=True)

    names = [path.name for path in cache.iterdir()]
    assert len(names) == 1 and FAKE_MODEL not in names[0]


def test_a_cached_mp3_keeps_its_type(fake, live, monkeypatch):
    live("flash")
    monkeypatch.setattr(voice, "_mime", lambda audio: "audio/mpeg")

    assert voice.say("hello", "en-IN")[1] == voice.say("hello", "en-IN")[1] == "audio/mpeg"


# Replay clips in the public repo


def replay_problems(folder):
    """Why the audio under folder may not be committed. Empty if it may."""
    manifests = [json.loads(path.read_text(encoding="utf-8")) for path in folder.rglob("*.json")]
    listed = {name for manifest in manifests for name in manifest.get("clips", {}).values()}
    problems = [f"voice_model is {m.get('voice_model')!r}" for m in manifests if m.get("voice_model") != FLASH]
    problems += [
        f"{path.name} is in no manifest"
        for path in folder.rglob("*")
        if path.suffix in (".wav", ".mp3", ".ogg") and path.name not in listed
    ]
    return problems


def test_committed_replay_audio_is_flash_only():
    assert replay_problems(sarvam.ROOT / "web" / "demo" / "replay") == []


@pytest.mark.parametrize("manifest", [
    {"voice_model": "bulbul:v3", "clips": {"greeting": "a.mp3"}},
    {"voice_model": "fake-expressive-model", "clips": {"greeting": "a.mp3"}},
    {"clips": {"greeting": "a.mp3"}},
    {"voice_model": "bulbul:v4-flash", "clips": {}},
], ids=["v3", "latest", "unnamed", "unlisted-audio"])
def test_the_replay_guard_refuses_other_audio(tmp_path, manifest):
    (tmp_path / "a.mp3").write_bytes(b"ID3")
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    assert replay_problems(tmp_path)
