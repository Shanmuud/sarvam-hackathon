"""The browser tests must give the same result on every machine."""
import pytest

from server import voice


@pytest.fixture(autouse=True)
def no_latest_tts_model(monkeypatch, tmp_path):
    """The app under test has no latest TTS model, whatever the developer's .env or shell says.

    With one, the demo shows its Compare voices panel and lays out differently. A test that wants
    it sets voice.MODEL_KEY itself, with monkeypatch.setenv.
    """
    monkeypatch.delenv(voice.MODEL_KEY, raising=False)
    monkeypatch.setattr(voice, "ENV_FILE", tmp_path / "no.env")
