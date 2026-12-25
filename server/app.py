"""Haan Ji HTTP API. Run: uvicorn server.app:app"""
import logging
import os
import pathlib
import uuid
from datetime import datetime, timezone

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from server import agent, sarvam, security
from server.store import Store

log = logging.getLogger("haanji")

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_OWNER_CHARS = 500
MAX_PENDING_MESSAGES = 3  # keeps one spoken reply short
MAX_OWNER_RETRIES = 2  # then the message is marked failed and dropped from the queue


class OwnerMessage(BaseModel):
    text: str = Field(max_length=MAX_OWNER_CHARS)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _line(role: str, text: str) -> dict:
    return {"role": role, "text": text, "ts": _now()}


def _timestamp(iso: str) -> float:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def _owner_line(message: dict, **extra) -> dict:
    return {"role": "owner", "text": message["text"], "ts": message["ts"], **extra}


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
    return True


def create_app(data_dir: pathlib.Path | None = None, web_dir: pathlib.Path = WEB_DIR) -> FastAPI:
    app = FastAPI(title="Haan Ji")
    store = Store(data_dir or os.environ.get("HAANJI_DATA_DIR") or ROOT / "server" / "data")
    for stored in store.list():
        if _backfill(stored):
            store.save(stored)
    limiter = security.CallLimiter(
        int(os.environ.get("HAANJI_MAX_CALLS_PER_IP_HOUR") or 10),
        int(os.environ.get("HAANJI_MAX_CALLS_PER_DAY") or 150),
        [_timestamp(call["started_at"]) for call in store.list() if call.get("started_at")],
    )
    app.add_middleware(security.NoStore)
    app.add_middleware(security.OwnerGate, token=os.environ.get("HAANJI_OWNER_TOKEN"))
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
        return JSONResponse({"detail": "Sarvam API call failed"}, status_code=502)

    def require(call_id: str) -> dict:
        call = store.get(call_id)
        if call is None:
            raise HTTPException(404, "No such call")
        return call

    def finish(call_id: str, ended_by: str | None = None) -> dict:
        """End the call and summarise it. Safe to repeat; retries a summary that failed."""
        with store.lock(call_id):
            call = require(call_id)
            if call["status"] == "ended":
                if call["summary_status"] in ("ready", "empty"):
                    return call
            else:
                call["status"], call["ended_by"] = "ended", ended_by
            call["summary_status"] = "pending"
            store.save(call)
            if not agent.heard_caller(call["transcript"]):
                call["summary_status"] = "empty"
            else:
                try:
                    call["summary"] = agent.summarise(call["transcript"])
                except Exception:  # whatever went wrong, the summary must not stay pending
                    log.exception("Summary crashed")
                call["summary_status"] = "ready" if call["summary"] else "failed"
            store.save(call)
            return call

    @app.post("/api/calls")
    def start_call(request: Request):
        refusal = limiter.refusal(request.client.host if request.client else "unknown")
        if refusal:
            raise HTTPException(429, refusal)
        language = agent.DEFAULT_LANGUAGE
        audio = sarvam.tts(agent.GREETING, language, store.tts_dir)
        call = {
            "call_id": uuid.uuid4().hex,
            "started_at": _now(),
            "status": "live",
            "language": language,
            "transcript": [_line("agent", agent.GREETING)],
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
        require(call_id)
        data = audio.file.read(MAX_AUDIO_BYTES + 1)
        if not data:
            raise HTTPException(400, "Empty audio")
        if len(data) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Audio too large")

        with store.lock(call_id):
            call = require(call_id)
            if call["status"] != "live":
                raise HTTPException(409, "Call has ended")

            caller_text, detected = sarvam.stt(data)
            language = agent.speakable(detected, call["language"])
            transcript = list(call["transcript"])
            hang_up = call.get("hangup_requested")
            previous = call.get("live_risk")
            if previous and previous.get("scam") is None:
                previous = None  # a repaired calls.json holds null where it had NaN
            risk = previous
            if caller_text:
                transcript.append(_line("caller", caller_text))
                if not hang_up:
                    risk = agent.assess(transcript) or previous
            else:
                language = call["language"]

            pending = call.get("pending_owner_messages", [])
            # After a failure the oldest goes alone, so one bad message cannot sink the others.
            batch = pending[:1] if pending and pending[0].get("attempts") else pending
            if hang_up:
                batch = []  # nothing but the warning is said; queued messages stay undelivered
            translations = agent.relay([m["text"] for m in batch], language)
            sent = [(m, said) for m, said in zip(batch, translations) if said]
            unsent = [m for m, said in zip(batch, translations) if not said]
            reply_audio = None
            if sent:
                # The owner's message is the reply, word for word.
                reply = " ".join(said for _, said in sent)
                delivered = transcript + [_owner_line(m) for m, _ in sent]
                done = agent.is_last_turn(delivered)
                if done:
                    reply = f"{reply} {agent.GOODBYE.get(language, agent.GOODBYE['en-IN'])}"
                try:
                    reply_audio = sarvam.tts(reply, language, store.tts_dir)
                except sarvam.SarvamError as e:
                    # A message Bulbul will not speak must not fail every later turn.
                    log.warning("Owner message not spoken: %s", e)
                    sent, unsent = [], batch
            if hang_up:
                reply, done = agent.hangup_warning(language), True
                reply_audio = sarvam.tts(reply, language, store.tts_dir)
                call["ended_by"] = "owner"
            elif not sent:
                if caller_text:
                    warning = ""
                    if agent.is_risky(risk, previous):
                        warning = risk["reason"] or "possible scam"
                    reply, done = agent.respond(transcript, language, warning)
                else:
                    reply, done = agent.REPEAT.get(language, agent.REPEAT["en-IN"]), False
                reply_audio = sarvam.tts(reply, language, store.tts_dir)

            gone = [m for m, _ in sent]
            for message in unsent:
                message["attempts"] = message.get("attempts", 0) + 1
                if message["attempts"] > MAX_OWNER_RETRIES:
                    gone.append(message)
                    transcript.append(_owner_line(message, failed=True))
            transcript += [_owner_line(m) for m, _ in sent]
            pending = [m for m in pending if m not in gone]

            # Saved only now, so a failed Sarvam call leaves the turn safe to retry.
            call["language"] = language
            call["live_risk"] = risk
            call["pending_owner_messages"] = pending
            call["transcript"] = transcript + [_line("agent", reply)]
            if done:
                call["status"] = "ended"
            store.save(call)

        if done:
            # Summarise after the reply is sent so the caller isn't kept waiting.
            background.add_task(finish, call_id)
        return {
            "caller_text": caller_text,
            "language": language,
            "reply_text": reply,
            "reply_audio_b64": reply_audio,
            "done": done,
        }

    @app.post("/api/calls/{call_id}/owner_message")
    def owner_message(call_id: str, message: OwnerMessage):
        require(call_id)
        text = message.text.strip()
        if not text:
            raise HTTPException(400, "Empty message")
        # Waits for a turn in progress, whose save would otherwise drop the message.
        with store.lock(call_id):
            call = require(call_id)
            if call["status"] != "live":
                raise HTTPException(409, "Call has ended")
            queue = call.setdefault("pending_owner_messages", [])
            if len(queue) >= MAX_PENDING_MESSAGES:
                raise HTTPException(429, "Too many messages waiting")
            queue.append({"text": text, "ts": _now()})
            store.save(call)
            return call

    @app.post("/api/calls/{call_id}/end")
    def end_call(call_id: str):
        require(call_id)
        return finish(call_id, ended_by="caller")

    @app.post("/api/calls/{call_id}/hangup")
    def hang_up_call(call_id: str):
        require(call_id)
        with store.lock(call_id):
            call = require(call_id)
            if call["status"] != "live":
                raise HTTPException(409, "Call has ended")
            call["hangup_requested"] = True
            store.save(call)
            return call

    @app.post("/api/calls/{call_id}/summary/retry")
    def retry_summary(call_id: str):
        if require(call_id)["status"] != "ended":
            raise HTTPException(409, "Call is still live")
        return finish(call_id)

    @app.get("/api/calls")
    def list_calls():
        return store.list()

    @app.get("/api/calls/{call_id}")
    def get_call(call_id: str):
        return require(call_id)

    # Mounted last so /api wins. html=True serves caller/index.html at /caller.
    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")

    return app


app = create_app()
