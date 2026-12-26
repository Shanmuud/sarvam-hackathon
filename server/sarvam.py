"""Thin HTTP client for the Sarvam APIs this app uses."""
import base64
import hashlib
import json as jsonlib
import logging
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading

import requests

log = logging.getLogger("kavalis")

API = "https://api.sarvam.ai"
ROOT = pathlib.Path(__file__).resolve().parent.parent

CHAT_MODEL = "sarvam-105b"
LIVE_CHAT_MODEL = "sarvam-105b-conversations"  # tuned for real-time dialogue, no reasoning
TTS_MODEL = "bulbul:v3"
TTS_SPEAKER = "ishita"  # a female Bulbul v3 voice: the agent is a woman
STT_MODEL = "saaras:v4"
DECISION_MODEL = "sarvam-prism"
TRANSLATE_MODEL = "mayura:v1"
# Words Saaras should listen for: missing one of these matters most.
SCAM_KEYTERMS = [
    "OTP", "UPI PIN", "CVV", "KYC", "AnyDesk", "TeamViewer", "APK", "screen share", "Aadhaar",
    "PAN card", "digital arrest", "safe custody account", "customs", "CBI", "RBI",
]

# One session, so that each request does not open its own TLS connection.
_session = requests.Session()
_session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=32))


class SarvamError(Exception):
    """A Sarvam call failed. The message never contains the API key."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def api_key() -> str:
    key = os.environ.get("SARVAM_API_KEY")
    if not key:
        env = ROOT / ".env"
        if env.exists():
            for line in env.read_text(encoding="utf-8-sig").splitlines():
                if line.startswith("SARVAM_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip("\"'")
                    break
    if not key:
        raise SarvamError("SARVAM_API_KEY is not set")
    return key


def _post(path: str, timeout: float = 60, **kwargs) -> dict:
    headers = {"api-subscription-key": api_key()}
    try:
        r = _session.post(f"{API}{path}", headers=headers, timeout=timeout, **kwargs)
    except requests.RequestException as e:
        raise SarvamError(f"{path}: {type(e).__name__}") from None
    if r.status_code >= 400:
        raise SarvamError(f"{path}: HTTP {r.status_code}: {r.text[:300]}", r.status_code)
    try:
        return r.json()
    except ValueError:
        raise SarvamError(f"{path}: response was not JSON") from None


def chat(messages: list[dict], model: str = CHAT_MODEL) -> str:
    body = {"model": model, "messages": messages}
    if model == CHAT_MODEL:
        body["reasoning_effort"] = None  # sarvam-105b reasons unless told not to
    else:
        # Left free, the conversation model answers in plain text some of the time.
        body["response_format"] = {"type": "json_object"}
    data = _post("/v1/chat/completions", json=body)
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise SarvamError("chat: unexpected response shape") from None
    if not content or not content.strip():
        raise SarvamError("chat: empty reply")
    return content.strip()


def decide(state: str, question_id: str, instructions: str, criteria: dict[str, str]) -> dict:
    """Sarvam Prism (Decisions API) choice question -> {"choice": ..., "probabilities": {...}}."""
    data = _post(
        "/v2/systemone",
        json={
            "model": DECISION_MODEL,
            "state": state,
            "questions": {
                question_id: {"type": "choice", "instructions": instructions, "criteria": criteria}
            },
        },
    )
    try:
        return data["answers"][question_id]
    except (KeyError, TypeError):
        raise SarvamError("decisions: unexpected response shape") from None


def decide_many(state: str, questions: dict[str, dict], timeout: float) -> dict:
    """Several Prism questions about one state in a single request -> {question_id: answer}."""
    data = _post(
        "/v2/systemone",
        timeout=timeout,
        json={"model": DECISION_MODEL, "state": state, "questions": questions},
    )
    answers = data.get("answers")
    if not isinstance(answers, dict):
        raise SarvamError("decisions: unexpected response shape")
    return answers


def translate(text: str, target_language: str) -> str:
    """Text in the target language, phrased the way people speak it. The source is auto-detected."""
    data = _post(
        "/translate",
        timeout=20,
        json={
            "input": text,
            "source_language_code": "auto",
            "target_language_code": target_language,
            "model": TRANSLATE_MODEL,
            "mode": "modern-colloquial",
        },
    )
    translated = data.get("translated_text")
    if not isinstance(translated, str) or not translated.strip():
        raise SarvamError("translate: unexpected response shape")
    return translated.strip()


def tts(text: str, language: str, cache_dir: pathlib.Path) -> str:
    """Base64 wav for text. Cached on disk by (voice, language, text) to save credits."""
    digest = hashlib.sha256(f"{TTS_MODEL}\n{TTS_SPEAKER}\n{language}\n{text}".encode("utf-8")).hexdigest()
    cached = cache_dir / f"{digest}.wav"
    if cached.exists():
        return base64.b64encode(cached.read_bytes()).decode("ascii")

    data = _post(
        "/text-to-speech",
        json={"text": text, "target_language_code": language, "model": TTS_MODEL, "speaker": TTS_SPEAKER},
    )
    try:
        audio_b64 = data["audios"][0]
        audio = base64.b64decode(audio_b64)
    except (KeyError, IndexError, TypeError, ValueError):
        raise SarvamError("tts: unexpected response shape") from None

    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = cached.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_bytes(audio)
    os.replace(tmp, cached)
    return audio_b64


def _audio_type(audio: bytes) -> tuple[str, str]:
    if audio[:4] == b"RIFF":
        return "turn.wav", "audio/wav"
    if audio[:4] == b"\x1a\x45\xdf\xa3":
        return "turn.webm", "audio/webm"
    if audio[:4] == b"OggS":
        return "turn.ogg", "audio/ogg"
    if audio[4:8] == b"ftyp":
        return "turn.mp4", "audio/mp4"
    return "turn.wav", "audio/wav"


def _to_wav(audio: bytes) -> bytes | None:
    """16 kHz mono wav via ffmpeg, cut at 30 s (the REST STT limit). None if it can't convert."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        src = pathlib.Path(tmp) / "in"
        dst = pathlib.Path(tmp) / "out.wav"
        src.write_bytes(audio)
        try:
            subprocess.run(
                [ffmpeg, "-y", "-loglevel", "error", "-i", str(src),
                 "-t", "30", "-ac", "1", "-ar", "16000", str(dst)],
                check=True, capture_output=True, timeout=30,
            )
        except (subprocess.SubprocessError, OSError):
            return None
        return dst.read_bytes()


def _transcribe(audio: bytes) -> dict:
    name, mime = _audio_type(audio)
    return _post(
        "/speech-to-text",
        files={"file": (name, audio, mime)},
        data={"model": STT_MODEL, "mode": "codemix", "keyterms": jsonlib.dumps(SCAM_KEYTERMS)},
    )


def stt(audio: bytes) -> tuple[str, str | None]:
    """(transcript, detected language code). Retries as wav if Saaras rejects the upload."""
    try:
        data = _transcribe(audio)
    except SarvamError as e:
        if e.status not in (400, 415, 422):
            raise
        wav = _to_wav(audio)
        if wav is None:
            raise
        log.warning("Saaras rejected the upload (HTTP %s), retrying as wav", e.status)
        data = _transcribe(wav)
    return (data.get("transcript") or "").strip(), data.get("language_code")
