"""Every spoken line (say), the tone of a reply, and Sarvam's newer TTS models.

The ID of the expressive model is private. It is read at call time and is kept
out of errors, logs and cache files.
"""
import base64
import hmac
import json
import os
import pathlib
import re
import time
from datetime import datetime, timezone
from typing import NamedTuple

import requests

from server import agent, sarvam

FLASH_MODEL = "bulbul:v4-flash"
MODEL_KEY = "SARVAM_EXPRESSIVE_TTS_MODEL"
ENV_FILE = sarvam.ROOT / ".env"
LOG_PATH = sarvam.ROOT / "data" / "tts_beta_log.jsonl"  # private feedback, gitignored
MAX_CHARS = 500
TIMEOUT = 90
CACHE_DIR = sarvam.ROOT / "server" / "data" / "tts"  # where say() keeps clips; the app sets its own

# The only tags the expressive model knows; it reads any other tag aloud.
EMOTIONS = ("happy", "sad", "angry", "fear", "confused", "lust", "whisper", "shout")
SOUNDS = ("LAUGH", "CRY", "SIGH", "COUGH")
KNOWN_TAGS = {f"<{name}>" for name in EMOTIONS} | {f"[{name}]" for name in SOUNDS}
ANY_TAG = re.compile(r"</?[A-Za-z_]+\s*/?>|\[/?[A-Za-z_]+\]")

# A live scam score this high makes the voice firm.
FIRM_SCAM = 0.7
CRITICAL_FLAGS = {"otp", "money", "identity", "threat"}

# Speaker, pace, pitch and loudness. The last three apply to Bulbul v4 Flash only.
TONES = {
    "warm": ("ritu_hi_customer_warm", 1.0, 0.05, 1.0),
    "cautious": ("roopa_hi_companion", 0.9, 0.0, 1.1),
    "firm": ("ratan_hi_recovery", 0.95, -0.1, 1.3),
    "brisk": ("shubh_enhi_banking", 1.2, 0.0, 0.9),
}
# A persona speaks its own language, so these replace the Hindi speakers above.
LANGUAGE_SPEAKERS = {
    "te-IN": {"warm": "kavitha_te_narration", "cautious": "kavitha_te_narration",
              "firm": "tarun_te_narration", "brisk": "tarun_te_narration"},
    "ta-IN": dict.fromkeys(TONES, "gokul_ta_narration"),
}


class Speech(NamedTuple):
    audio: bytes
    mime: str
    ms: int


def tone_for(live_risk: dict | None) -> str:
    """warm, cautious, firm or brisk (a sales call), from a call's live_risk."""
    risk = live_risk or {}
    scam, spam, genuine = (risk.get(key) or 0 for key in ("scam", "spam", "genuine"))
    # live_risk carries the flag's label as its reason, not the flag itself.
    flags = {label: key for key, (_, label) in agent.FLAGS.items()}
    flag = risk.get("flag") or flags.get(risk.get("reason"))
    if scam >= FIRM_SCAM or flag in CRITICAL_FLAGS:
        return "firm"
    if flag == "sales" or spam > max(scam, genuine):
        return "brisk"
    if scam >= agent.RISK_CAUTION:
        return "cautious"
    return "warm"


def _env_file_value() -> str:
    """The model in .env, read the way script/leak_guard.py reads it."""
    if not ENV_FILE.exists():
        return ""
    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        name, _, value = line.strip().removeprefix("export ").partition("=")
        if name.strip() == MODEL_KEY:
            value = value.strip()
            if value[:1] in ("'", '"'):
                return value[1:].partition(value[0])[0]
            return value.partition(" #")[0].strip()
    return ""


def expressive_model() -> str:
    """The environment, then .env (as sarvam.api_key does), then Bulbul v4 Flash."""
    return os.environ.get(MODEL_KEY) or _env_file_value() or FLASH_MODEL


def _settings(language: str, tone: str, expressive: bool) -> dict:
    """Everything a TTS request sends apart from the text."""
    speaker, pace, pitch, loudness = TONES[tone]
    speaker = LANGUAGE_SPEAKERS.get(language, {}).get(tone, speaker)
    model = expressive_model() if expressive else FLASH_MODEL
    settings = {"model": model, "language_code": language, "speaker": speaker}
    if model == FLASH_MODEL:
        settings |= {"pace": pace, "pitch": pitch, "loudness": loudness}
    return settings


def setup_key(language: str, tone: str, expressive: bool) -> str:
    """Names a voice setup in caches. Keyed with the API key, so the model ID cannot be guessed from it."""
    setup = json.dumps(_settings(language, tone, expressive), sort_keys=True)
    return hmac.new(sarvam.api_key().encode(), setup.encode(), "sha256").hexdigest()[:16]


def strip_tags(text: str, keep: set[str] = frozenset()) -> str:
    text = ANY_TAG.sub(lambda m: m.group() if m.group() in keep else " ", text)
    return " ".join(text.split())


def clip(text: str, limit: int = MAX_CHARS) -> str:
    """At most limit characters, cut between words."""
    if len(text) <= limit:
        return text
    head = text[: limit + 1]
    return (head.rsplit(" ", 1)[0] if " " in head else text[:limit]).rstrip()


def _redact(value, model: str):
    """value with the private model ID removed from every string in it."""
    if model == FLASH_MODEL or value is None:
        return value
    text = json.dumps(value, ensure_ascii=False)
    return json.loads(re.sub(re.escape(model), "[model]", text, flags=re.IGNORECASE))


def _log(entry: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as log_file:
        log_file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _mime(audio: bytes) -> str:
    if audio[:3] == b"ID3" or audio[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    return "audio/wav"


def speak(text: str, language: str, tone: str, expressive: bool = False) -> Speech:
    """Text spoken in one of the TONES, by the expressive model if asked. REST only."""
    settings = _settings(language, tone, expressive)
    model, speaker = settings["model"], settings["speaker"]
    text = clip(strip_tags(text, keep=frozenset() if model == FLASH_MODEL else KNOWN_TAGS))
    payload = settings | {"text": text}

    started = time.perf_counter()
    try:
        response = requests.post(
            f"{sarvam.API}/text-to-speech",
            headers={"api-subscription-key": sarvam.api_key()},
            json=payload,
            timeout=TIMEOUT,
        )
    except requests.RequestException as e:
        raise sarvam.SarvamError(f"/text-to-speech: {type(e).__name__}") from None
    ms = round((time.perf_counter() - started) * 1000)

    try:
        body = response.json()
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    status = response.status_code
    if expressive:
        error = body.get("error")
        request_id = body.get("request_id") or (error.get("request_id") if isinstance(error, dict) else None)
        _log(_redact({
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "speaker": speaker, "language_code": language, "status": status, "ms": ms,
            "request_id": request_id, "warnings": body.get("warnings"),
            "x_tts_warnings": response.headers.get("x-tts-warnings"), "error": error,
        }, model))
    # The response body can name the model, so it never goes into an exception.
    if status >= 400:
        raise sarvam.SarvamError(f"/text-to-speech: HTTP {status}", status)
    try:
        audio = base64.b64decode(body["audios"][0])
    except (KeyError, IndexError, TypeError, ValueError):
        raise sarvam.SarvamError("tts: unexpected response shape") from None
    return Speech(audio, _mime(audio), ms)


def use_cache(cache_dir: pathlib.Path) -> None:
    """Keep the clips say() makes in this directory."""
    global CACHE_DIR
    CACHE_DIR = cache_dir


def spoken_form(text: str, language: str) -> str:
    """The text as the voice should be given it. What the call shows is unchanged."""
    # Written in Latin letters, the Hindi voice makes the name sound like "CBI".
    return text.replace("Kavalis", "कवालिस") if language == "hi-IN" else text


def say(text: str, language: str, *, fixed: bool = False, tone: str = "warm") -> tuple[str, str]:
    """A line of the call, spoken: (base64 audio, mime type). Every spoken line goes through here.

    fixed marks a scripted line (greeting, repeat, goodbye, hang-up warning) and tone is one of
    TONES. Bulbul v3 takes neither yet.
    """
    return sarvam.tts(spoken_form(text, language), language, CACHE_DIR), "audio/wav"


def briefing_lines(summary: dict, short: bool = False) -> list[tuple[str, str]]:
    """Two English sentences about a finished call, each with the tags that go before it.

    short leaves out the caller's own words, for when the full version is too long to speak.
    """
    # who and what come from the caller's words, so they may not bring tags of their own.
    who, what = (clip(strip_tags(str(summary.get(key, ""))), 120).rstrip(" .!?") for key in ("who", "what"))
    if short:
        who = "someone"
    verdict = summary.get("verdict")
    if verdict == "scam":
        return [
            ("[SIGH]", "A caller seemed to be trying to cheat us." if short
             else f"A caller saying they are {who} seemed to be trying to cheat us."),
            ("<happy>", "Please don't worry, Kavalis took the call for you and you are safe."),
        ]
    if verdict == "spam":
        return [
            ("<happy>", f"{who.capitalize() if short else who} called to sell or promote something."),
            ("", "Nothing to worry about, you can happily ignore it."),
        ]
    if short:
        return [("<happy>", "It was a real call."), ("", "Please check the app to see what it was about.")]
    return [("<happy>", f"It was a real call, from {who}."), ("", f"It was about this: {what}.")]
