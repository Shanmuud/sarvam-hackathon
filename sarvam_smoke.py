"""Round trip through three Sarvam products:
sarvam-105b (chat) writes a Hindi line -> Bulbul (TTS) speaks it -> Saaras (STT) transcribes it back.
Run: python sarvam_smoke.py   (needs SARVAM_API_KEY in .env)
"""
import base64
import os
import pathlib

import requests

API = "https://api.sarvam.ai"


def load_key() -> str:
    env = pathlib.Path(__file__).with_name(".env")
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("SARVAM_API_KEY="):
                os.environ.setdefault("SARVAM_API_KEY", line.split("=", 1)[1].strip())
    key = os.environ.get("SARVAM_API_KEY")
    if not key:
        raise SystemExit("SARVAM_API_KEY missing")
    return key


KEY = load_key()
HEADERS = {"api-subscription-key": KEY}


def chat(prompt: str) -> str:
    r = requests.post(
        f"{API}/v1/chat/completions",
        headers={**HEADERS, "Authorization": f"Bearer {KEY}"},
        json={"model": "sarvam-105b", "messages": [{"role": "user", "content": prompt}]},
        timeout=60,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


def tts(text: str, out: pathlib.Path) -> pathlib.Path:
    r = requests.post(
        f"{API}/text-to-speech",
        headers=HEADERS,
        json={"text": text, "target_language_code": "hi-IN", "model": "bulbul:v3"},
        timeout=60,
    )
    r.raise_for_status()
    out.write_bytes(base64.b64decode(r.json()["audios"][0]))
    return out


def stt(audio: pathlib.Path) -> str:
    with audio.open("rb") as f:
        r = requests.post(
            f"{API}/speech-to-text",
            headers=HEADERS,
            files={"file": (audio.name, f, "audio/wav")},
            data={"model": "saaras:v4", "mode": "transcribe"},
            timeout=60,
        )
    r.raise_for_status()
    return r.json()["transcript"]


if __name__ == "__main__":
    line = chat("Write one short, cheerful Hindi sentence (Devanagari, under 15 words) wishing someone a happy New Year. Reply with the sentence only.")
    print("sarvam-105b:", line)
    wav = tts(line, pathlib.Path("smoke.wav"))
    print("bulbul: wrote", wav)
    print("saaras:", stt(wav))
