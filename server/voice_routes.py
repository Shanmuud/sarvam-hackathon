"""Parent briefing and TTS comparison endpoints."""
import base64
import hashlib
import json
import os
import pathlib
import threading
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from server import sarvam, voice
from server.store import Store

# The comparison only ever speaks these, so it cannot be used to spend credits.
SAMPLES = {
    "hinglish": ("hi-IN", "<happy> Arre, aapka parcel aa gaya hai! Bas ek minute ke liye darwaza khol dijiye."),
    "hindi": ("hi-IN", "[SIGH] यह कॉल धोखाधड़ी वाली लग रही थी। <happy> घबराइए मत, आप बिलकुल सुरक्षित हैं।"),
    "telugu": ("te-IN", "<happy> అమ్మా, మీ మందులు ఈ రోజు సాయంత్రం ఇంటికి వస్తాయి."),
}
LABELS = {"a": "Bulbul v4 Flash", "b": "Sarvam's latest TTS model"}
SENTENCE_CHARS = 230  # two sentences and their tags stay under voice.MAX_CHARS


class BriefingRequest(BaseModel):
    language: Literal["hi-IN", "te-IN", "ta-IN"]


def _b64(audio: bytes) -> str:
    return base64.b64encode(audio).decode("ascii")


def _write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def build_router(store: Store) -> APIRouter:
    router = APIRouter()
    compare_lock = threading.Lock()  # one paid request per sample and side

    @router.post("/api/calls/{call_id}/briefing")
    def briefing(call_id: str, request: BriefingRequest):
        """The call in two warm sentences, in the parent's language. Made once per language."""
        if store.get(call_id) is None:
            raise HTTPException(404, "No such call")
        language = request.language
        with store.lock(call_id):
            call = store.get(call_id)
            if not call["summary"]:
                raise HTTPException(409, "The call has no summary yet")
            cached = call.get("briefings", {}).get(language)
            folder = store.data_dir / "briefings"
            if cached and (folder / cached["audio"]).is_file():
                audio = (folder / cached["audio"]).read_bytes()
                return {"text": cached["text"], "audio_b64": _b64(audio),
                        "mime": cached["mime"], "language": language}

            lines = [
                (tag, voice.clip(sarvam.translate(sentence, language), SENTENCE_CHARS))
                for tag, sentence in voice.briefing_lines(call["summary"])
            ]
            tagged = " ".join(f"{tag} {line}".strip() for tag, line in lines)
            speech = voice.speak(tagged, language, "warm", expressive=True)
            text = voice.strip_tags(tagged)
            extension = "mp3" if speech.mime == "audio/mpeg" else "wav"
            name = f"{call['call_id']}.{language}.{extension}"
            _write(folder / name, speech.audio)
            call.setdefault("briefings", {})[language] = {"text": text, "audio": name, "mime": speech.mime}
            store.save(call)
            return {"text": text, "audio_b64": _b64(speech.audio), "mime": speech.mime, "language": language}

    def side(sample: str, key: str) -> dict:
        language, text = SAMPLES[sample]
        expressive = key == "b"
        # Keyed without the model ID; a changed line or setup gets a new file.
        configured = expressive and voice.expressive_model() != voice.FLASH_MODEL
        digest = hashlib.sha256(f"{language}\n{text}\n{configured}".encode()).hexdigest()[:12]
        path = store.data_dir / "tts_compare" / f"{sample}-{key}-{digest}.json"
        if path.is_file():
            cached = json.loads(path.read_text(encoding="utf-8"))
        else:
            speech = voice.speak(text, language, "warm", expressive=expressive)
            cached = {"audio_b64": _b64(speech.audio), "mime": speech.mime, "ms": speech.ms}
            _write(path, json.dumps(cached).encode("utf-8"))
        return {"label": LABELS[key], **cached}

    @router.get("/api/demo/tts-compare")
    def tts_compare(sample: str):
        if sample not in SAMPLES:
            raise HTTPException(400, f"sample must be one of: {', '.join(SAMPLES)}")
        with compare_lock:
            a, b = side(sample, "a"), side(sample, "b")
        return {"sample_text": voice.strip_tags(SAMPLES[sample][1]), "a": a, "b": b}

    return router
