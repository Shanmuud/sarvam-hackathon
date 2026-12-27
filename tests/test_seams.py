"""The seams other work builds on: voice.say, reply_audio_mime and agent.assess(extra=...)."""
import base64

import pytest

from server import agent, sarvam, turns, voice
from tests.test_app import WAV, client, fake, say, send, start  # noqa: F401  (fixtures)

SPY_AUDIO, SPY_MIME = "c3B5", "audio/x-spy"


@pytest.fixture
def spoken(monkeypatch):
    """Every line given to voice.say, as (text, language, fixed). Nothing may go round it."""
    lines = []

    def spy(text, language, *, fixed=False, tone="warm"):
        lines.append((text, language, fixed))
        return SPY_AUDIO, SPY_MIME

    def bypassed(*args):
        raise AssertionError("a line was spoken without voice.say")

    monkeypatch.setattr(voice, "say", spy)
    monkeypatch.setattr(sarvam, "tts", bypassed)
    return lines


def assert_spoken(body, spoken, text, fixed):
    assert body["reply_text"] == text
    assert (body["reply_audio_b64"], body["reply_audio_mime"]) == (SPY_AUDIO, SPY_MIME)
    assert spoken[-1] == (text, "hi-IN", fixed)


def test_say_speaks_with_bulbul_into_the_apps_cache(client, fake, tmp_path):
    audio, mime = voice.say("नमस्ते", "hi-IN")

    assert base64.b64decode(audio).decode() == "hi-IN:नमस्ते"
    assert mime == "audio/wav"
    assert len(list((tmp_path / "data" / "tts").glob("*.wav"))) == 1


def test_greeting_and_reply_go_through_say(client, fake, spoken):
    body = start(client)
    assert_spoken(body, spoken, agent.GREETING, fixed=True)

    body = say(client, body["call_id"]).json()
    assert_spoken(body, spoken, fake.reply["reply"], fixed=False)


def test_the_repeat_line_goes_through_say(client, fake, spoken):
    fake.transcript = ""
    call_id = start(client)["call_id"]

    assert_spoken(say(client, call_id).json(), spoken, agent.REPEAT["hi-IN"], fixed=True)


def test_a_set_line_in_place_of_a_bad_reply_is_scripted(client, fake, spoken):
    fake.reply = "not json"
    call_id = start(client)["call_id"]

    assert_spoken(say(client, call_id).json(), spoken, agent.REPEAT["hi-IN"], fixed=True)


def test_the_turn_limit_goodbye_goes_through_say(client, fake, spoken, monkeypatch):
    monkeypatch.setattr(turns, "MAX_TURNS_PER_CALL", 1)
    call_id = start(client)["call_id"]

    assert_spoken(say(client, call_id).json(), spoken, agent.GOODBYE["hi-IN"], fixed=True)


def test_the_owner_relay_goes_through_say(client, fake, spoken):
    call_id = start(client)["call_id"]
    send(client, call_id, "Call later")

    assert_spoken(say(client, call_id).json(), spoken, "<hi-IN>Call later", fixed=False)


def test_the_hang_up_warning_goes_through_say(client, fake, spoken):
    call_id = start(client)["call_id"]
    client.post(f"/api/calls/{call_id}/hangup")

    assert_spoken(say(client, call_id).json(), spoken, agent.HANGUP_WARNING["hi-IN"], fixed=True)


# --- assess(extra=...) --------------------------------------------------------

TRANSCRIPT = [{"role": "caller", "text": "Send the OTP now"}]
EXTRA = {"rushed": {"instructions": "Is the caller rushing?", "criteria": {"yes": "Rushes.", "no": "Does not."}}}
CORE = {"verdict": {"choice": "genuine", "probabilities": {"genuine": 1}}, "flag": {"choice": "none"}}


def test_extra_questions_ride_on_the_same_request(fake):
    fake.prism_body = {"answers": {**CORE, "rushed": {"choice": "yes", "probabilities": {"yes": 0.8, "no": 0.2}}}}

    risk = agent.assess(TRANSCRIPT, extra=EXTRA)

    [body] = fake.bodies("/v2/systemone")
    assert set(body["questions"]) == {"verdict", "flag", "rushed"}
    assert body["questions"]["rushed"] == {"type": "choice", **EXTRA["rushed"]}
    assert risk["signals"] == {"rushed": {"choice": "yes", "probabilities": {"yes": 0.8, "no": 0.2}}}
    assert risk["genuine"] == 1.0


def test_without_extra_there_are_no_signals(fake):
    assert "signals" not in agent.assess(TRANSCRIPT)


@pytest.mark.parametrize("answer", [
    None, "yes", {"choice": "yes"}, {"probabilities": {"yes": 1}},
    {"choice": "maybe", "probabilities": {"yes": 1}},
    {"choice": "yes", "probabilities": {"yes": float("nan"), "no": "high"}},
], ids=["missing", "not-a-dict", "no-probabilities", "no-choice", "unknown-choice", "not-numbers"])
def test_an_unusable_extra_answer_is_left_out_of_a_good_score(fake, answer):
    fake.prism_body = {"answers": {**CORE, "rushed": answer}}

    risk = agent.assess(TRANSCRIPT, extra=EXTRA)

    assert risk["signals"] == {}
    assert risk["genuine"] == 1.0


def test_an_extra_question_cannot_replace_the_verdict(fake):
    hijack = {"verdict": {"instructions": "?", "criteria": {"yes": "y", "no": "n"}}}

    risk = agent.assess(TRANSCRIPT, extra=hijack)

    assert fake.bodies("/v2/systemone")[0]["questions"]["verdict"]["instructions"] == agent.INSTRUCTIONS
    assert risk["signals"] == {}
