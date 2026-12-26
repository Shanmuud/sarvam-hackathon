"""The voice-note shield's endpoint."""
import pathlib

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from server import agent, security, shield
from server.sessions import current_session
from server.settings import setting

TOO_MANY = (
    "Too many voice note checks for now. Please try again later, and call the sender back yourself "
    "before sending any money."
)


def build_router(cache_dir: pathlib.Path, trust_proxy: bool = False) -> APIRouter:
    router = APIRouter()
    # The same caps as new calls, counted apart from them: checking notes must not stop calls being answered.
    per_day = int(setting("MAX_CALLS_PER_DAY") or 150)
    limiter = security.CallLimiter(
        int(setting("MAX_CALLS_PER_IP_HOUR") or 10),
        int(setting("MAX_CALLS_PER_NETWORK_HOUR") or per_day),
        per_day,
        [],
    )

    @router.post("/api/shield/voice-note")
    def voice_note(
        request: Request,
        audio: UploadFile = File(...),
        language: str = Form(""),
        session: str = Depends(current_session),
    ):
        if language and language not in agent.LANGUAGES:
            raise HTTPException(400, "Unknown language")
        wav = shield.prepare(audio.file.read(shield.MAX_BYTES + 1))
        # Counted here: a refused note has cost no credits.
        if limiter.refusal(session, security.client_ip(request.scope, trust_proxy)):
            raise HTTPException(429, TOO_MANY)
        return shield.judge(wav, language or None, cache_dir)

    return router
