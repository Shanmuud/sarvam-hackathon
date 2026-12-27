"""Kavalis HTTP API. Run: uvicorn server.app:app"""
import logging
import mimetypes
import pathlib
import uuid

from fastapi import BackgroundTasks, Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from server import agent, events, sarvam, security, sessions, voice
from server import shield_routes, telephony, voice_routes
from server.sessions import current_session
from server.settings import setting
from server.store import Store, timestamp
from server.turns import Calls, line, now

log = logging.getLogger("kavalis")
mimetypes.add_type("application/manifest+json", ".webmanifest")  # not every system knows it

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_OWNER_CHARS = 500
MAX_PENDING_MESSAGES = 3  # keeps one spoken reply short


class OwnerMessage(BaseModel):
    text: str = Field(max_length=MAX_OWNER_CHARS)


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
    app = FastAPI(title="Kavalis")
    store = Store(data_dir or setting("DATA_DIR") or ROOT / "server" / "data")
    calls = Calls(store)
    for stored in store.all_calls():
        if _backfill(stored):
            store.save(stored)
    per_day = int(setting("MAX_CALLS_PER_DAY") or 150)
    limiter = security.CallLimiter(
        int(setting("MAX_CALLS_PER_IP_HOUR") or 10),
        int(setting("MAX_CALLS_PER_NETWORK_HOUR") or per_day),  # off unless set
        per_day,
        [timestamp(call["started_at"]) for call in store.all_calls() if call.get("started_at")],
    )
    trust_proxy = setting("TRUST_PROXY") == "1"
    app.add_middleware(sessions.SessionCookie, trust_proxy=trust_proxy)
    app.add_middleware(security.NoStore)
    owner_token = setting("OWNER_TOKEN")
    app.add_middleware(security.OwnerGate, token=owner_token)
    # Shows phone calls and turns the phone line on. Its own setting, so a public demo can take real
    # calls without the owner token locking the site for every visitor.
    phone_token = setting("PHONE_TOKEN") or owner_token
    # Added after the gate so it wraps it: preflights need no token and a 401 stays readable.
    origins = [o.strip().rstrip("/") for o in (setting("ALLOWED_ORIGINS") or "").split(",")]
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

    def visible(request: Request, session: str = Depends(current_session)) -> tuple[str, ...]:
        """Whose calls this request may see: its own, and the phone's with the phone token."""
        if phone_token and security.has_owner_token(request.scope, phone_token):
            return session, telephony.SESSION
        return (session,)

    def own_call(call_id: str, sessions: tuple = Depends(visible)) -> None:
        """404, as for no call at all, so that ids of other visitors' calls cannot be told apart."""
        if not any(store.owns(call_id, session) for session in sessions):
            raise HTTPException(404, "No such call")

    owned = [Depends(own_call)]

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    def open_call(session: str, **extra) -> tuple[dict, str, str]:
        """A new call, greeted: (the record, the greeting's audio, its mime type)."""
        language = agent.DEFAULT_LANGUAGE
        audio, mime = voice.say(agent.GREETING, language, fixed=True)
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
            **extra,
        }
        store.save(call, session)
        return call, audio, mime

    @app.post("/api/calls")
    def start_call(request: Request, session: str = Depends(current_session)):
        refusal = limiter.refusal(session, security.client_ip(request.scope, trust_proxy))
        if refusal:
            raise HTTPException(429, refusal)
        call, audio, mime = open_call(session)
        return {
            "call_id": call["call_id"],
            "reply_text": agent.GREETING,
            "reply_audio_b64": audio,
            "reply_audio_mime": mime,
            "language": call["language"],
        }

    @app.post("/api/calls/{call_id}/turn", dependencies=owned)
    def turn(call_id: str, background: BackgroundTasks, audio: UploadFile = File(...)):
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

    @app.post("/api/calls/{call_id}/owner_message", dependencies=owned)
    def owner_message(call_id: str, message: OwnerMessage):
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

    @app.post("/api/calls/{call_id}/end", dependencies=owned)
    def end_call(call_id: str, request: Request):
        call = calls.finish(call_id, ended_by="caller")
        if owner_token and not security.from_owner(request.scope["headers"], owner_token):
            # A caller may end the call, but the record of it is the owner's.
            return {"call_id": call_id, "status": call["status"]}
        return call

    @app.post("/api/calls/{call_id}/hangup", dependencies=owned)
    def hang_up_call(call_id: str):
        with calls.editing(call_id) as call:
            if call["status"] != "live":
                raise HTTPException(409, "Call has ended")
            call["hangup_requested"] = True
        return call

    @app.post("/api/calls/{call_id}/summary/retry", dependencies=owned)
    def retry_summary(call_id: str):
        if calls.require(call_id)["status"] != "ended":
            raise HTTPException(409, "Call is still live")
        return calls.finish(call_id, owner=True)

    @app.get("/api/events")
    async def call_events(sessions: tuple = Depends(visible)):
        return StreamingResponse(
            events.stream(store, *sessions),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/calls")
    def list_calls(sessions: tuple = Depends(visible)):
        return store.list(*sessions)

    @app.get("/api/calls/{call_id}", dependencies=owned)
    def get_call(call_id: str):
        return calls.require(call_id)

    app.include_router(voice_routes.build_router(store, visible))
    app.include_router(telephony.build_router(calls, open_call, limiter, phone_token, trust_proxy))
    app.include_router(shield_routes.build_router(store.tts_dir, trust_proxy))

    # Mounted last so /api wins. html=True serves caller/index.html at /caller.
    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")

    return app


app = create_app()
