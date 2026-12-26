"""Haan Ji HTTP API. Run: uvicorn server.app:app"""
import logging
import os
import pathlib
import uuid
from datetime import datetime

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from server import agent, events, sarvam, security
from server import shield_routes, voice_routes
from server.store import Store
from server.turns import Calls, line, now

log = logging.getLogger("haanji")

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_OWNER_CHARS = 500
MAX_PENDING_MESSAGES = 3  # keeps one spoken reply short


class OwnerMessage(BaseModel):
    text: str = Field(max_length=MAX_OWNER_CHARS)


def _timestamp(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _backfill(call: dict) -> bool:
    """Fill in what an older or interrupted record lacks. True if it changed."""
    ended = call.get("status") == "ended"
    status = call.get("summary_status")
    if status is not None and not (ended and status == "pending"):
        return False
    if call.get("summary"):
        status = "ready"
    elif not ended:
        status = "pending"
    else:
        # Nothing is writing it any more: say so, so it can be retried.
        status = "failed" if agent.heard_caller(call.get("transcript", [])) else "empty"
    call["summary_status"] = status
    call.setdefault("ended_by", None)
    call.setdefault("hangup_requested", False)
    call.setdefault("live_risk", None)
    call.setdefault("pending_owner_messages", [])
    return True


def create_app(data_dir: pathlib.Path | None = None, web_dir: pathlib.Path = WEB_DIR) -> FastAPI:
    app = FastAPI(title="Haan Ji")
    store = Store(data_dir or os.environ.get("HAANJI_DATA_DIR") or ROOT / "server" / "data")
    calls = Calls(store)
    for stored in store.list():
        if _backfill(stored):
            store.save(stored)
    limiter = security.CallLimiter(
        int(os.environ.get("HAANJI_MAX_CALLS_PER_IP_HOUR") or 10),
        int(os.environ.get("HAANJI_MAX_CALLS_PER_DAY") or 150),
        [_timestamp(call["started_at"]) for call in store.list() if call.get("started_at")],
    )
    app.add_middleware(security.NoStore)
    owner_token = os.environ.get("HAANJI_OWNER_TOKEN")
    app.add_middleware(security.OwnerGate, token=owner_token)
    # Added after the gate so it wraps it: preflights need no token and a 401 stays readable.
    origins = [o.strip().rstrip("/") for o in os.environ.get("HAANJI_ALLOWED_ORIGINS", "").split(",")]
    if any(origins):
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[o for o in origins if o],
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @app.exception_handler(sarvam.SarvamError)
    def sarvam_failed(request: Request, exc: sarvam.SarvamError):
        log.warning("Sarvam call failed: %s", exc)
        # What Sarvam said stays in the log.
        status = f" (HTTP {exc.status})" if exc.status else ""
        return JSONResponse({"detail": f"Sarvam request failed{status}"}, status_code=502)

    @app.post("/api/calls")
    def start_call(request: Request):
        refusal = limiter.refusal(request.client.host if request.client else "unknown")
        if refusal:
            raise HTTPException(429, refusal)
        language = agent.DEFAULT_LANGUAGE
        audio = sarvam.tts(agent.GREETING, language, store.tts_dir)
        call = {
            "call_id": uuid.uuid4().hex,
            "started_at": now(),
            "status": "live",
            "language": language,
            "transcript": [line("agent", agent.GREETING)],
            "summary": None,
            "live_risk": None,
            "pending_owner_messages": [],
            "summary_status": "pending",
            "ended_by": None,
            "hangup_requested": False,
        }
        store.save(call)
        return {
            "call_id": call["call_id"],
            "reply_text": agent.GREETING,
            "reply_audio_b64": audio,
            "language": language,
        }

    @app.post("/api/calls/{call_id}/turn")
    def turn(call_id: str, background: BackgroundTasks, audio: UploadFile = File(...)):
        calls.require(call_id)
        data = audio.file.read(MAX_AUDIO_BYTES + 1)
        if not data:
            raise HTTPException(400, "Empty audio")
        if len(data) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Audio too large")
        reply = calls.turn(call_id, data)
        if reply["done"]:
            # Summarise after the reply is sent so the caller isn't kept waiting.
            background.add_task(calls.finish, call_id)
        return reply

    @app.post("/api/calls/{call_id}/owner_message")
    def owner_message(call_id: str, message: OwnerMessage):
        calls.require(call_id)
        text = message.text.strip()
        if not text:
            raise HTTPException(400, "Empty message")
        with calls.editing(call_id) as call:
            if call["status"] != "live":
                raise HTTPException(409, "Call has ended")
            queue = call["pending_owner_messages"]
            if len(queue) >= MAX_PENDING_MESSAGES:
                raise HTTPException(429, "Too many messages waiting")
            queue.append({"text": text, "ts": now()})
        return call

    @app.post("/api/calls/{call_id}/end")
    def end_call(call_id: str, request: Request):
        calls.require(call_id)
        call = calls.finish(call_id, ended_by="caller")
        if owner_token and not security.from_owner(request.scope["headers"], owner_token):
            # A caller may end the call, but the record of it is the owner's.
            return {"call_id": call_id, "status": call["status"]}
        return call

    @app.post("/api/calls/{call_id}/hangup")
    def hang_up_call(call_id: str):
        calls.require(call_id)
        with calls.editing(call_id) as call:
            if call["status"] != "live":
                raise HTTPException(409, "Call has ended")
            call["hangup_requested"] = True
        return call

    @app.post("/api/calls/{call_id}/summary/retry")
    def retry_summary(call_id: str):
        if calls.require(call_id)["status"] != "ended":
            raise HTTPException(409, "Call is still live")
        return calls.finish(call_id, owner=True)

    @app.get("/api/events")
    async def call_events():
        return StreamingResponse(
            events.stream(store),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/calls")
    def list_calls():
        return store.list()

    @app.get("/api/calls/{call_id}")
    def get_call(call_id: str):
        return calls.require(call_id)

    app.include_router(voice_routes.build_router(store))
    app.include_router(shield_routes.build_router(store.tts_dir))

    # Mounted last so /api wins. html=True serves caller/index.html at /caller.
    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")

    return app


app = create_app()
