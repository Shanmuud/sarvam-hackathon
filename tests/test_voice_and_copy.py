"""The agent is one woman, speaks Tamil too, and promises only what happens."""
import pytest

from server import agent, sarvam, voice
from tests.test_app import client, fake, start  # noqa: F401  (fixtures)

LINES = {"hang-up": agent.HANGUP_WARNING, "goodbye": agent.GOODBYE, "repeat": agent.REPEAT}


def test_bulbul_speaks_with_a_female_voice(client, fake):
    start(client)

    assert fake.bodies("/text-to-speech")[0]["speaker"] == "ishita"


def test_a_clip_made_by_another_speaker_is_not_reused(fake, tmp_path, monkeypatch):
    sarvam.tts("नमस्ते", "hi-IN", tmp_path)
    monkeypatch.setattr(sarvam, "TTS_SPEAKER", "priya")

    sarvam.tts("नमस्ते", "hi-IN", tmp_path)

    assert fake.count("/text-to-speech") == 2


@pytest.mark.parametrize("name", LINES)
def test_there_is_a_tamil_line(name):
    letters = [char for char in LINES[name]["ta-IN"] if char.isalpha() and not char.isascii()]

    assert letters and all("\u0b80" <= char <= "\u0bff" for char in letters)


def test_the_hindi_lines_are_spoken_by_a_woman():
    spoken = " ".join([agent.GREETING, *(lines["hi-IN"] for lines in LINES.values())])

    assert "पहुँचा दूँगी" in spoken and "bol rahi hoon" in spoken
    assert not any(masculine in spoken for masculine in ("दूँगा", "raha hoon", "रहा हूँ", "गया हूँ"))


def test_the_model_is_told_to_speak_as_a_woman():
    assert "a woman" in agent.SYSTEM_PROMPT and "feminine" in agent.SYSTEM_PROMPT


@pytest.mark.parametrize("language", ["en-IN", "hi-IN", "te-IN", "ta-IN"])
def test_the_hang_up_line_does_not_claim_a_report_was_filed(language):
    said = agent.HANGUP_WARNING[language]

    for claim in ("This call has been reported", "रिपोर्ट कर दी गई", "రిపోర్ట్ చేయబడింది", "புகார் செய்யப்பட்டது"):
        assert claim not in said


def test_the_hang_up_line_says_what_was_noted():
    assert agent.HANGUP_WARNING["en-IN"].endswith("Your words have been noted for a fraud report.")


# Bulbul v3 reads the Latin spelling in the Hindi greeting as something like "CBI".
def test_the_hindi_voice_is_given_the_name_as_it_should_sound(client, fake):
    body = start(client)

    assert "Kavalis" in body["reply_text"]
    assert fake.bodies("/text-to-speech")[0]["text"] == body["reply_text"].replace("Kavalis", "कवालिस")


def test_other_languages_keep_the_name_as_written(fake):
    voice.say("This is Kavalis.", "en-IN")

    assert fake.bodies("/text-to-speech")[0]["text"] == "This is Kavalis."
