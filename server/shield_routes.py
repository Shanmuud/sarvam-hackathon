"""The voice-note shield's endpoint."""
import os
import pathlib

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from server import agent, security, shield

TOO_MANY = (
    "Too many voice note checks for now. Please try again later, and call the sender back yourself "
    "before sending any money."
)


def build_router(cache_dir: pathlib.Path) -> APIRouter:
    router = APIRouter()
    # The same caps as new calls, counted apart from them: checking notes must not stop calls being answered.
    limiter = security.CallLimiter(
        int(os.environ.get("HAANJI_MAX_CALLS_PER_IP_HOUR") or 10),
        int(os.environ.get("HAANJI_MAX_CALLS_PER_DAY") or 150),
        [],
    )

    @router.post("/api/shield/voice-note")
    def voice_note(request: Request, audio: UploadFile = File(...), language: str = Form("")):
        if language and language not in agent.LANGUAGES:
            raise HTTPException(400, "Unknown language")
        wav = shield.prepare(audio.file.read(shield.MAX_BYTES + 1))
        # Counted here: a refused note has cost no credits.
        if limiter.refusal(request.client.host if request.client else "unknown"):
            raise HTTPException(429, TOO_MANY)
        return shield.judge(wav, language or None, cache_dir)

    return router
