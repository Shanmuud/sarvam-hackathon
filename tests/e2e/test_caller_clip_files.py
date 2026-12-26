"""The bundled sample-caller clips and the script that makes them. No browser, no network."""
import io
import pathlib
import shutil
import wave

import pytest

from scripts import make_clips

WEB = pathlib.Path(__file__).resolve().parents[2] / "web"
CLIPS = WEB / "caller" / "clips"
NAMES = [f"{scenario}-{n}" for scenario in ("kyc", "delivery", "arrest") for n in (1, 2, 3)]
ALLOWED_TAGS = {"<angry>", "<fear>", "<confused>", "<shout>", "<whisper>", "[COUGH]", "[SIGH]"}


def test_every_line_in_the_script_has_a_bundled_clip():
    assert [line.name for line in make_clips.LINES] == NAMES
    assert sorted(path.stem for path in CLIPS.glob("*.wav")) == sorted(NAMES)


def test_the_clips_are_mono_speech_and_under_one_and_a_half_megabytes():
    total = 0
    for name in NAMES:
        data = (CLIPS / f"{name}.wav").read_bytes()
        total += len(data)
        with wave.open(io.BytesIO(data)) as w:
            assert w.getnchannels() == 1
            assert 1 < w.getnframes() / w.getframerate() < 15, name
    assert total < 1_500_000


def test_lines_use_only_the_allowed_tags():
    import re

    for line in make_clips.LINES:
        assert set(re.findall(r"<[^>]*>|\[[^\]]*\]", line.text)) <= ALLOWED_TAGS, line.name


def test_every_request_sends_model_text_language_code_and_speaker():
    line = make_clips.LINES[0]

    body = make_clips.request_body(line, "some-model")

    assert sorted(body) == ["language_code", "model", "speaker", "text"]
    assert body["model"] == "some-model"
    assert body["language_code"] == line.language


def test_flash_gets_no_tags():
    tagged = make_clips.Line("x", "hi-IN", "voice", "<angry> जल्दी कीजिए [SIGH] अभी।", [])

    assert make_clips.request_body(tagged, "bulbul:v4-flash")["text"] == "जल्दी कीजिए अभी।"
    assert make_clips.request_body(tagged, "another-model")["text"] == tagged.text


def test_the_model_comes_from_the_environment_and_falls_back_to_flash(monkeypatch, tmp_path):
    monkeypatch.setattr(make_clips, "ENV_FILE", tmp_path / ".env")
    monkeypatch.delenv(make_clips.MODEL_VAR, raising=False)
    assert make_clips.tts_model() == "bulbul:v4-flash"

    (tmp_path / ".env").write_text(f"{make_clips.MODEL_VAR}=from-file\n", encoding="utf-8")
    assert make_clips.tts_model() == "from-file"

    monkeypatch.setenv(make_clips.MODEL_VAR, "from-env")
    assert make_clips.tts_model() == "from-env"


def test_a_failed_request_never_shows_the_response_body(monkeypatch):
    class Refused:
        status_code = 400

        def json(self):
            return {"error": {"message": "unknown model secret-model", "code": "invalid_request_error"}}

        text = "unknown model secret-model"

    monkeypatch.setattr(make_clips.requests, "post", lambda *args, **kwargs: Refused())
    monkeypatch.setattr(make_clips.sarvam, "api_key", lambda: "dummy")

    with pytest.raises(make_clips.ClipError) as caught:
        make_clips.synthesise(make_clips.LINES[0], "secret-model")

    assert "secret-model" not in str(caught.value)
    assert "400" in str(caught.value)


@pytest.mark.parametrize("heard, problem", [
    ("Hello sir, main SBI se bol raha hoon, aapka KYC", None),
    ("angry Hello sir, SBI KYC", "a tag was read aloud"),
    ("Hello sir, how are you", "missing words"),
])
def test_the_round_trip_check(heard, problem):
    line = make_clips.Line("x", "hi-IN", "voice", "text", [("kyc", "केवाईसी"), ("sbi", "एसबीआई")])

    assert make_clips.check(line, heard) == problem


def test_the_flash_flag_beats_the_configured_model(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv(make_clips.MODEL_VAR, "private-model")
    asked = []

    def bundled_clip(line, model):
        asked.append(model)
        return CLIPS / f"{line.name}.wav"

    monkeypatch.setattr(make_clips, "raw_speech", bundled_clip)
    monkeypatch.setattr(make_clips, "resample", lambda source, target, rate: shutil.copy(source, target))
    monkeypatch.setattr(make_clips, "CLIPS_DIR", tmp_path)
    monkeypatch.setattr(make_clips.sarvam, "stt", lambda data: ("", "hi-IN"))

    make_clips.main(["--flash"])

    assert asked == ["bulbul:v4-flash"] * len(NAMES)
    assert "voice model: bulbul:v4-flash" in capsys.readouterr().out
