"""The landing page copy for the Beta Testers track. No browser, no network."""
import pathlib
import re

from server import sarvam

HTML = (pathlib.Path(__file__).resolve().parents[2] / "web" / "index.html").read_text(encoding="utf-8")
TEXT = " ".join(re.sub(r"<[^>]+>", " ", HTML).split())


def test_the_page_is_aimed_at_the_beta_testers_track():
    assert "Beta Testers track" in TEXT
    assert "track 05" not in TEXT


def test_the_product_list_names_the_new_voice_and_a_working_translate():
    products = re.search(r'<dl class="products">(.*?)</dl>', HTML, re.DOTALL).group(1)

    assert "<dt>Sarvam's latest TTS model</dt>" in products
    assert "<dt>Translate</dt>" in products
    assert "<dt>Sarvam-105B</dt>" in products
    assert "In progress" not in TEXT


def test_the_page_says_which_voice_speaks_what():
    # True whether or not KAVALIS_LIVE_VOICE is set: these are static pages.
    assert "Live replies use Bulbul v3, or v4 Flash when the live voice is switched on" in TEXT
    assert "can also speak a call's set lines" in TEXT


def test_the_latest_model_is_only_claimed_for_the_briefing_and_the_comparison():
    assert "the parent briefing and the Compare voices panel" in TEXT
    assert "heard in the sample callers" not in TEXT
    assert "sample scam callers" not in TEXT


def test_the_page_attributes_no_timing_to_the_latest_model():
    assert "the time each one took" not in TEXT
    assert not re.search(r"\d+\s*ms\b", TEXT)


def test_the_page_states_no_statistics():
    # The ticket allows a figure only beside a source link, and the page cites none.
    assert not re.search(r"\d+(\.\d+)?\s*%|₹\s*\d|\bcrore\b|\blakh\b", TEXT)


def test_the_demo_names_no_bulbul_version_the_setting_could_change():
    demo = (pathlib.Path(__file__).resolve().parents[2] / "web" / "demo" / "index.html").read_text(encoding="utf-8")

    assert sarvam.TTS_MODEL.startswith("bulbul:")  # another family needs a new label
    assert "<strong>Bulbul</strong>" in demo
    assert "briefing, comparison, optional set lines" in demo  # expressive mode
    assert "Bulbul v3" not in demo  # KAVALIS_LIVE_VOICE moves the replies to Bulbul v4 Flash
    assert "scammer" not in demo  # one sample caller is a genuine delivery
