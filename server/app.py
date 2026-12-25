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

from server import agent, sarvam
from server.store import Store

log = logging.getLogger("haanji")

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
MAX_AUDIO_BYTES = 10 * 1024 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _line(role: str, text: str) -> dict:
    return {"role": role, "text": text, "ts": _now()}


def create_app(data_dir: pathlib.Path | None = None, web_dir: pathlib.Path = WEB_DIR) -> FastAPI:
    app = FastAPI(title="Haan Ji")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    store = Store(data_dir or os.environ.get("HAANJI_DATA_DIR") or ROOT / "server" / "data")
    # Calls the agent has closed (done=true) whose summary is still being written.
    closing: set[str] = set()

    @app.exception_handler(sarvam.SarvamError)
    def sarvam_failed(request: Request, exc: sarvam.SarvamError):
        log.warning("Sarvam call failed: %s", exc)
        return JSONResponse({"detail": "Sarvam API call failed"}, status_code=502)

    def require(call_id: str) -> dict:
        call = store.get(call_id)
        if call is None:
            raise HTTPException(404, "No such call")
        return call

    def finish(call_id: str) -> dict:
        """End the call and summarise it. Safe to repeat; retries a summary that failed."""
        with store.lock(call_id):
            call = require(call_id)
            if call["status"] == "ended" and call["summary"] is not None:
                return call
            call["status"] = "ended"
            store.save(call)
            call["summary"] = agent.summarise(call["transcript"])
            store.save(call)
            closing.discard(call_id)
            return call

    @app.post("/api/calls")
    def start_call():
        language = agent.DEFAULT_LANGUAGE
        audio = sarvam.tts(agent.GREETING, language, store.tts_dir)
        call = {
            "call_id": uuid.uuid4().hex,
            "started_at": _now(),
            "status": "live",
            "language": language,
            "transcript": [_line("agent", agent.GREETING)],
            "summary": None,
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
            if call["status"] != "live" or call_id in closing:
                raise HTTPException(409, "Call has ended")

            caller_text, detected = sarvam.stt(data)
            language = agent.speakable(detected, call["language"])
            transcript = list(call["transcript"])
            if caller_text:
                transcript.append(_line("caller", caller_text))
                reply, done = agent.respond(transcript, language)
            else:
                language = call["language"]
                reply, done = agent.REPEAT.get(language, agent.REPEAT["en-IN"]), False
            reply_audio = sarvam.tts(reply, language, store.tts_dir)

            # Saved only now, so a failed Sarvam call leaves the turn safe to retry.
            call["language"] = language
            call["transcript"] = transcript + [_line("agent", reply)]
            store.save(call)
            if done:
                closing.add(call_id)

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

    @app.post("/api/calls/{call_id}/end")
    def end_call(call_id: str):
        require(call_id)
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
