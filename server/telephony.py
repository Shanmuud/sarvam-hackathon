"""Real phone calls: Twilio Voice webhooks in front of the same call pipeline as the web.

Twilio posts here when the number rings and after each thing the caller says, and plays what we
answer with. Callers are real people, so their calls are filed under a session of their own
(SESSION) that only the owner's token opens.

Twilio gives up on a webhook after 15 seconds, and whatever goes wrong it must get TwiML back.
Nothing from a request or an error is logged: they can carry the caller's number and the account SID.
"""
import base64
import hashlib
import hmac
import logging
import os
import pathlib
import re
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable
from urllib.parse import parse_qsl, quote, urlsplit
from xml.sax.saxutils import escape, quoteattr

import requests
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response

from server import agent, sarvam, security, sessions
from server.settings import setting
from server.turns import Calls

log = logging.getLogger("kavalis")

SESSION = "phone"  # web sessions are 32 hex digits, so no cookie can ever name this one
PREFIX = "/api/telephony"
AUDIO_TTL = 600
ANSWER_WITHIN = 12  # seconds for all of a webhook's work: Twilio gives up at 15
RECORDING_TIMEOUT = 8
RETRY_PAUSE = 0.5  # a recording may not be ready the moment Twilio tells us of it
MAX_BODY_BYTES = 64 * 1024
MAX_RECORDING_BYTES = 10 * 1024 * 1024
OVER = {"completed", "busy", "failed", "no-answer", "canceled"}
ENV_FILE = sarvam.ROOT / ".env"

# Said by Twilio's own voice: it is what is left when Sarvam cannot speak.
SORRY = (
    '<Say voice="Polly.Aditi" language="hi-IN">'
    "माफ़ कीजिए, अभी बात नहीं हो पा रही। कृपया थोड़ी देर बाद फिर कॉल करें।</Say><Hangup/>"
)

now = time.time  # replaced in tests
# Not agent.POOL: a turn waits on a job there.
WORKERS = ThreadPoolExecutor(max_workers=16, thread_name_prefix="kavalis-phone")


def secret(name: str) -> str:
    """A Twilio credential: the environment, else .env, as the Sarvam key is read."""
    value = os.environ.get(name)
    if value or not ENV_FILE.exists():
        return value or ""
    for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        key, _, value = line.strip().removeprefix("export ").partition("=")
        if key.strip() == name:
            return value.strip().strip("\"'")
    return ""


def signature(token: str, url: str, params: list[tuple[str, str]]) -> str:
    """X-Twilio-Signature: HMAC-SHA1 of the URL followed by each POST name and value, sorted by name.

    https://www.twilio.com/docs/usage/security#validating-requests
    """
    text = url + "".join(name + value for name, value in sorted(set(params)))
    digest = hmac.new(token.encode("utf-8"), text.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def _with_and_without_port(url: str) -> list[str]:
    """Twilio is not consistent about signing a default port, so its own library accepts both."""
    parts = urlsplit(url)
    if parts.port is not None:
        bare = parts.netloc.rsplit(":", 1)[0]
        return [url, parts._replace(netloc=bare).geturl()]
    port = 443 if parts.scheme == "https" else 80
    return [url, parts._replace(netloc=f"{parts.netloc}:{port}").geturl()]


class Clips:
    """Reply audio waiting to be played, under links nobody can guess, for ten minutes."""

    def __init__(self):
        self._lock = threading.Lock()
        self._clips: dict[str, tuple[float, bytes, str]] = {}

    def _expire(self) -> None:
        moment = now()
        for token in [t for t, (expires, _, _) in self._clips.items() if expires <= moment]:
            del self._clips[token]

    def add(self, audio: bytes, mime: str) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._expire()
            self._clips[token] = (now() + AUDIO_TTL, audio, mime)
        return token

    def get(self, token: str) -> tuple[bytes, str] | None:
        with self._lock:
            self._expire()
            clip = self._clips.get(token)
        return clip and clip[1:]


def _download(url: str) -> bytes:
    """The wav of a recording, or nothing. The credentials are only ever sent to Twilio."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not (parts.hostname or "").endswith(".twilio.com"):
        if url:
            log.warning("Ignored a recording that is not on twilio.com")
        return b""
    sid, token = secret("TWILIO_ACCOUNT_SID"), secret("TWILIO_AUTH_TOKEN")
    auth = (sid, token) if sid and token else None
    deadline = time.monotonic() + RECORDING_TIMEOUT
    while True:
        try:
            response = requests.get(url + ".wav", auth=auth, timeout=RECORDING_TIMEOUT)
        except requests.RequestException as e:
            log.warning("Recording not downloaded: %s", type(e).__name__)
            return b""
        if response.status_code == 200:
            return response.content if len(response.content) <= MAX_RECORDING_BYTES else b""
        if response.status_code != 404 or time.monotonic() + RETRY_PAUSE >= deadline:
            log.warning("Recording not downloaded: HTTP %s", response.status_code)
            return b""
        time.sleep(RETRY_PAUSE)


def _twiml(body: str = "") -> Response:
    return Response(f'<?xml version="1.0" encoding="UTF-8"?><Response>{body}</Response>',
                    media_type="application/xml")


def build_router(
    calls: Calls,
    open_call: Callable[..., tuple[dict, str, str]],
    limiter: security.CallLimiter,
    phone_token: str | None,
    trust_proxy: bool,
) -> APIRouter:
    router = APIRouter()
    store = calls.store
    clips = Clips()
    auth_token = secret("TWILIO_AUTH_TOKEN")
    public_base = (setting("PUBLIC_BASE_URL") or "").rstrip("/")
    insecure = setting("TELEPHONY_INSECURE") == "1"
    enabled = bool(phone_token and (auth_token or insecure))  # no one could see a call without it
    if enabled and not auth_token:
        log.warning("Telephony accepts unsigned requests: local testing only")

    def base_url(request: Request) -> str:
        """Where Twilio reaches this app: it is what gets signed, and what links must start with."""
        if public_base:
            return public_base
        scheme, host = request.url.scheme, request.url.netloc
        if trust_proxy:
            https = sessions._is_https(request.scope, request.headers, trust_proxy)
            scheme, host = "https" if https else "http", request.headers.get("host", host)
        return f"{scheme}://{host}{request.scope.get('root_path', '')}"

    async def webhook(request: Request) -> dict[str, str]:
        """The posted fields, once it is certain that Twilio sent them."""
        if not enabled:
            raise HTTPException(503, "Telephony is not configured")
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY_BYTES:
                raise HTTPException(413, "Request too large")
        params = parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True)
        if auth_token:
            path = security._route_path(request.scope)
            query = request.scope.get("query_string", b"").decode("latin-1")
            url = base_url(request) + quote(path) + (f"?{query}" if query else "")
            offered = request.headers.get("x-twilio-signature", "").encode("latin-1")
            if not any(
                hmac.compare_digest(offered, signature(auth_token, u, params).encode("ascii"))
                for u in _with_and_without_port(url)
            ):
                log.warning("Refused a telephony request with a bad signature")
                raise HTTPException(403, "Bad signature")
        return dict(params)

    def play(request: Request, speech_b64: str, mime: str) -> str:
        token = clips.add(base64.b64decode(speech_b64), mime)
        return f"<Play>{escape(f'{base_url(request)}{PREFIX}/audio/{token}')}</Play>"

    def listen(request: Request, call_id: str) -> str:
        action = f"{base_url(request)}{PREFIX}/twilio/turn?call_id={call_id}"
        # For when Twilio records nothing and goes on to the next verb instead of calling action.
        return (
            f'<Record maxLength="15" timeout="2" playBeep="false" trim="trim-silence" action={quoteattr(action)}/>'
            f"<Redirect>{escape(action)}</Redirect>"
        )

    def finish(call_id: str) -> None:
        try:
            calls.finish(call_id, ended_by="caller")
        except Exception as e:
            log.warning("Phone call not closed: %s", type(e).__name__)

    @router.post(f"{PREFIX}/twilio/incoming")
    def incoming(request: Request, form: dict = Depends(webhook)):
        if limiter.phone_refusal():
            return _twiml(SORRY)
        digits = re.sub(r"\D", "", form.get("From", ""))
        try:
            call, audio, mime = WORKERS.submit(
                open_call,
                SESSION,
                source="phone",
                caller_last4=digits[-4:] if len(digits) >= 7 else "",
                call_sid=form.get("CallSid", ""),
            ).result(ANSWER_WITHIN)
        except Exception as e:
            log.warning("Phone call not answered: %s", type(e).__name__)
            return _twiml(SORRY)
        return _twiml(play(request, audio, mime) + listen(request, call["call_id"]))

    @router.post(f"{PREFIX}/twilio/turn")
    def turn(request: Request, background: BackgroundTasks, call_id: str = "", form: dict = Depends(webhook)):
        if not store.owns(call_id, SESSION):
            return _twiml("<Hangup/>")
        recording = "" if form.get("RecordingDuration") == "0" else form.get("RecordingUrl", "")
        hung_up = form.get("Digits") == "hangup"

        def work() -> dict:
            return calls.turn(call_id, _download(recording) if recording else b"")

        future = WORKERS.submit(work)
        try:
            reply = future.result(ANSWER_WITHIN)
        except HTTPException:  # the call has ended meanwhile
            background.add_task(finish, call_id)
            return _twiml("<Hangup/>")
        except Exception as e:  # including being too slow: the turn is left to finish by itself
            log.warning("Phone turn failed: %s", type(e).__name__)
            background.add_task(finish, call_id)
            return _twiml(SORRY)
        if hung_up:
            background.add_task(finish, call_id)
            return _twiml("<Hangup/>")
        said = play(request, reply["reply_audio_b64"], reply["reply_audio_mime"])
        if reply["done"]:
            background.add_task(finish, call_id)
            return _twiml(said + "<Hangup/>")
        return _twiml(said + listen(request, call_id))

    @router.post(f"{PREFIX}/twilio/status")
    def status(background: BackgroundTasks, form: dict = Depends(webhook)):
        """Twilio's call status callback: the only word we get if the caller hangs up while listening."""
        sid = form.get("CallSid")
        if form.get("CallStatus") in OVER and sid:
            for call in store.list(SESSION):
                if call.get("call_sid") == sid:
                    background.add_task(finish, call["call_id"])
        return _twiml()

    @router.get(PREFIX + "/audio/{token}")
    def audio(token: str):
        clip = clips.get(token)
        if not clip:
            raise HTTPException(404, "No such audio")
        return Response(clip[0], media_type=clip[1], headers={"Cache-Control": "no-store"})

    return router
