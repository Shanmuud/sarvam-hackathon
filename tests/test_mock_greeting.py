"""Both scripted demos open with the greeting a live call opens with."""
import pytest

from server import agent, sarvam


@pytest.mark.parametrize("script", ["web/caller/caller.js", "web/dashboard/mock.js"])
def test_the_mock_greeting_is_the_live_greeting(script):
    source = (sarvam.ROOT / script).read_text(encoding="utf-8")

    assert f"'{agent.GREETING}'" in source
    assert "kaun bol raha hai?'" not in source.replace(agent.GREETING, "")  # no second, older greeting
