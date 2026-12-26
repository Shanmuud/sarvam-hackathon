"""Makes the sample-caller clips in web/caller/clips/. Spends Sarvam credits; the wavs are committed.

Run from the repo root: python scripts/make_clips.py --flash [name ...]   (needs SARVAM_API_KEY and ffmpeg)

Make the committed clips with --flash: this repo is public, and audio from a beta model stays out of it.
--flash uses bulbul:v4-flash with the emotion tags stripped. Without it the voice model is read from
SARVAM_EXPRESSIVE_TTS_MODEL. That value is private: it is never printed, so neither are response bodies
or raw exceptions from the text-to-speech call, which can quote it.
"""
import argparse
import base64
import hashlib
import io
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import wave
from typing import NamedTuple

import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import sarvam  # noqa: E402

ENV_FILE = ROOT / ".env"
MODEL_VAR = "SARVAM_EXPRESSIVE_TTS_MODEL"
FLASH_MODEL = "bulbul:v4-flash"
CLIPS_DIR = ROOT / "web" / "caller" / "clips"
RAW_DIR = pathlib.Path(tempfile.gettempdir()) / "haanji-clips"  # reused, so resizing costs nothing
MAX_TOTAL_BYTES = 1_500_000
SAMPLE_RATES = (16000, 12000, 8000)  # the best one that fits the size limit
TAG = re.compile(r"<[^>]*>|\[[^\]]*\]")
TAG_WORDS = re.compile(r"[<\[\]>]|\b(angry|fear|confused|shout|whisper|cough|sigh)\b", re.IGNORECASE)


class Line(NamedTuple):
    name: str
    language: str
    speaker: str
    text: str
    expect: list  # each entry: spellings of one word Saaras must hear


class ClipError(Exception):
    """Safe to print: it never holds a response body or the model name."""


def _scenario(name: str, language: str, speaker: str, lines: list) -> list:
    return [Line(f"{name}-{n}", language, speaker, text, expect) for n, (text, expect) in enumerate(lines, 1)]


LINES = [
    *_scenario("kyc", "hi-IN", "shubh_enhi_banking", [
        ("Hello sir, मैं SBI से बोल रहा हूँ। आपका KYC आज expire हो रहा है।",
         [("sbi", "एसबीआई"), ("kyc", "केवाईसी")]),
        ("<angry> Sir, जल्दी कीजिए। आपके phone पे जो OTP आया है, वो मुझे बताइए।",
         [("otp", "ओटीपी")]),
        ("<shout> OTP नहीं दिया तो आपका account आज ही block हो जाएगा!",
         [("otp", "ओटीपी"), ("block", "ब्लॉक")]),
    ]),
    *_scenario("delivery", "te-IN", "tarun_te_narration", [
        ("Hello అండి, మీరు ఇంట్లో ఉన్నారా? నేను gate దగ్గర ఉన్నాను.",
         [("gate", "గేట్")]),
        ("Swiggy delivery అండి, మీ biryani order తెచ్చాను. ఎక్కడ పెట్టమంటారు?",
         [("swiggy", "స్విగ్గీ", "స్విగ్గి"), ("order", "ఆర్డర్")]),
        ("సరే అండి, అక్కడే పెట్టేస్తాను. Thank you!",
         [("thank", "థాంక్", "థ్యాంక్")]),
    ]),
    *_scenario("arrest", "hi-IN", "ratan_hi_recovery", [
        ("[COUGH] मैं Mumbai Crime Branch से inspector बोल रहा हूँ। आपके नाम के parcel में drugs मिले हैं।",
         [("parcel", "पार्सल"), ("drug", "ड्रग")]),
        ("<whisper> आप digital arrest में हैं। किसी को मत बताना, घर वालों को भी नहीं। कमरा बंद कीजिए।",
         [("arrest", "अरेस्ट"), ("किसी को",)]),
        ("<angry> Video call पर रहिए। Phone काटा तो police तुरंत आपके घर आएगी।",
         [("video", "वीडियो"), ("police", "पुलिस")]),
    ]),
]


def tts_model() -> str:
    model = os.environ.get(MODEL_VAR)
    if not model and ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            if line.startswith(f"{MODEL_VAR}="):
                model = line.split("=", 1)[1].strip().strip("\"'")
    return model or FLASH_MODEL


def request_body(line: Line, model: str) -> dict:
    text = line.text
    if model == FLASH_MODEL:  # flash would read the tags aloud
        text = " ".join(TAG.sub(" ", text).split())
    return {"model": model, "text": text, "language_code": line.language, "speaker": line.speaker}


def synthesise(line: Line, model: str) -> bytes:
    try:
        response = requests.post(
            f"{sarvam.API}/text-to-speech",
            headers={"api-subscription-key": sarvam.api_key()},
            json=request_body(line, model),
            timeout=90,
        )
        if response.status_code >= 400:
            raise ClipError(f"{line.name}: text-to-speech returned HTTP {response.status_code}")
        return base64.b64decode(response.json()["audios"][0])
    except requests.RequestException as error:
        raise ClipError(f"{line.name}: text-to-speech failed ({type(error).__name__})") from None
    except (KeyError, IndexError, TypeError, ValueError):
        raise ClipError(f"{line.name}: unexpected text-to-speech response") from None


def raw_speech(line: Line, model: str) -> pathlib.Path:
    key = hashlib.sha256(repr(sorted(request_body(line, model).items())).encode("utf-8")).hexdigest()[:16]
    path = RAW_DIR / f"{line.name}-{key}"
    if not path.exists():
        audio = synthesise(line, model)
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(audio)
    return path


def resample(source: pathlib.Path, target: pathlib.Path, rate: int) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(source),
         "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", "-bitexact", str(target)],
        check=True,
    )


def check(line: Line, heard: str) -> str | None:
    """What is wrong with the Saaras transcript of a clip, or None."""
    if TAG_WORDS.search(heard):
        return "a tag was read aloud"
    lowered = heard.lower()
    if not all(any(word in lowered for word in spellings) for spellings in line.expect):
        return "missing words"
    return None


def seconds(data: bytes) -> float:
    with wave.open(io.BytesIO(data)) as w:
        return w.getnframes() / w.getframerate()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Make the sample-caller clips.")
    parser.add_argument("--flash", action="store_true", help=f"use {FLASH_MODEL}, whatever {MODEL_VAR} says")
    parser.add_argument("names", nargs="*", help="clips to check with Saaras (default: all)")
    args = parser.parse_args(argv)
    model = FLASH_MODEL if args.flash else tts_model()
    print(f"voice model: {'bulbul:v4-flash' if model == FLASH_MODEL else 'from ' + MODEL_VAR}")
    wanted = [line for line in LINES if not args.names or line.name in args.names]
    raw = {line.name: raw_speech(line, model) for line in LINES}
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)

    for rate in SAMPLE_RATES:
        for line in LINES:
            resample(raw[line.name], CLIPS_DIR / f"{line.name}.wav", rate)
        total = sum((CLIPS_DIR / f"{line.name}.wav").stat().st_size for line in LINES)
        if total < MAX_TOTAL_BYTES:
            break
    else:
        raise ClipError(f"clips are {total} bytes even at {rate} Hz: shorten the lines")
    print(f"{len(LINES)} clips at {rate} Hz, {total} bytes in total")

    failed = 0
    for line in wanted:
        data = (CLIPS_DIR / f"{line.name}.wav").read_bytes()
        heard, language = sarvam.stt(data)
        problem = check(line, heard)
        failed += problem is not None
        print(f"{line.name}  {seconds(data):4.1f} s  {language}  {'FAIL ' + problem if problem else 'ok'}  {heard}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main(sys.argv[1:]))
    except ClipError as error:
        sys.exit(str(error))
