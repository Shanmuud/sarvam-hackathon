"""The dashboard's scam ladder reads Prism's warning sign by its words, so every one must be listed."""
import pathlib

from server import agent

STORY = (pathlib.Path(__file__).parents[1] / "web" / "dashboard" / "story.js").read_text(encoding="utf-8")


def test_the_ladder_knows_every_warning_sign():
    missing = [label for _, label in agent.FLAGS.values()
               if f"'{label}':" not in STORY and f'"{label}":' not in STORY]

    assert missing == []
