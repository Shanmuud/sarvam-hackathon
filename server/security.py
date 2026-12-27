"""Who may use the API, and how often a new call may be started."""
import hmac
import ipaddress
import re
import threading
import time
from collections import deque
from urllib.parse import parse_qs

from starlette.responses import JSONResponse

now = time.time  # replaced in tests

HOUR = 3600
DAY = 24 * HOUR
# Hops that are never the visitor, besides private addresses: Cloudflare (https://www.cloudflare.com/ips/),
# which fronts hosts such as Render.
PROXY_NETWORKS = [ipaddress.ip_network(cidr) for cidr in """
    173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18
    190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13
    104.24.0.0/14 172.64.0.0/13 131.0.72.0/22 2400:cb00::/32 2606:4700::/32 2803:f800::/32
    2405:b500::/32 2405:8100::/32 2a06:98c0::/29 2c0f:f248::/32
""".split()]
SCRIPTED_DEMO = "add ?mock=1 to the page address to watch the scripted demo, which needs no call."
# What a caller needs: everything else under /api/ belongs to the owner.
CALLER_POSTS = re.compile(r"/api/calls(/[^/]+/(turn|end))?")
VOICE_NOTE_PATH = "/api/shield/voice-note"  # the shield anyone may try
EVENTS_PATH = "/api/events"  # EventSource cannot send headers, so this one takes ?token=
# Twilio cannot send the owner token: these check its signature instead (server/telephony.py).
TELEPHONY_POSTS = {f"/api/telephony/twilio/{name}" for name in ("incoming", "turn", "status")}
TELEPHONY_AUDIO = re.compile(r"/api/telephony/audio/[A-Za-z0-9_-]+")  # the unguessable link is the key


def _is_public(method: str, path: str) -> bool:
    if method == "POST" and (path == VOICE_NOTE_PATH or path in TELEPHONY_POSTS or CALLER_POSTS.fullmatch(path)):
        return True
    if method == "GET" and TELEPHONY_AUDIO.fullmatch(path):
        return True
    return path.startswith("/api/demo/")


def _route_path(scope) -> str:
    """The path the router will match, without the prefix the app is served under."""
    root = scope.get("root_path", "")
    return re.sub(r"^" + re.escape(root) + r"(?=/|$)", "", scope["path"])


def client_ip(scope, trust_proxy: bool) -> str:
    """The visitor's address. X-Forwarded-For counts only behind a proxy we were told to trust.

    Proxies add to the right of it, and a visitor can type anything on the left, so it is the
    right-most address that is not itself a proxy.
    """
    peer = scope["client"][0] if scope.get("client") else "unknown"
    if not trust_proxy:
        return peer
    chain = ",".join(v.decode("latin-1") for name, v in scope["headers"] if name == b"x-forwarded-for")
    added = None  # the right-most entry, the one our own proxy wrote
    for entry in reversed(chain.split(",")):
        try:
            address = ipaddress.ip_address(entry.strip())
        except ValueError:
            break
        added = added or str(address)
        if address.is_global and not any(address in network for network in PROXY_NETWORKS):
            return str(address)
    return added or peer


def from_owner(headers: list[tuple[bytes, bytes]], token: str) -> bool:
    """True if the request's X-Owner-Token header holds the owner's token."""
    return _matches((value for name, value in headers if name == b"x-owner-token"), token.encode("utf-8"))


def has_owner_token(scope, token: str) -> bool:
    """True if this request shows the owner's token: in the header, or as ?token= for the events."""
    if from_owner(scope["headers"], token):
        return True
    if _route_path(scope) != EVENTS_PATH:
        return False
    query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
    return _matches((value.encode("utf-8") for value in query.get("token", [])), token.encode("utf-8"))


def _matches(offered, token: bytes) -> bool:
    return any(hmac.compare_digest(value, token) for value in offered)


class OwnerGate:
    """Asks for the owner's token on every /api/ route a caller does not need.

    A middleware, so that routes added later are covered without doing anything.
    """

    def __init__(self, app, token: str | None):
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if self.token and scope["type"] in ("http", "websocket"):
            path = _route_path(scope)
            if path.startswith("/api/") and not _is_public(scope.get("method", ""), path):
                if not has_owner_token(scope, self.token):
                    return await self._refuse(scope, receive, send)
        await self.app(scope, receive, send)

    async def _refuse(self, scope, receive, send):
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        response = JSONResponse({"detail": "Owner token required"}, status_code=401)
        await response(scope, receive, send)


class NoStore:
    """Transcripts must not be kept by browsers or proxies."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET":
            return await self.app(scope, receive, send)
        path = _route_path(scope)
        if not (path == "/api/calls" or path.startswith("/api/calls/")):
            return await self.app(scope, receive, send)

        async def send_uncached(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), (b"cache-control", b"no-store")]
            await send(message)

        await self.app(scope, receive, send_uncached)


class CallLimiter:
    """New calls spend credits: so many an hour per visitor and per address, so many in all per day.

    A visitor is a session at an address. A cap on an address alone, when set, also holds whoever
    throws the cookie away to start afresh. Kept in memory: the day's count is restored from the
    stored calls after a restart.
    """

    def __init__(self, per_visitor_hour: int, per_address_hour: int, per_day: int, started: list[float]):
        self.per_visitor_hour = per_visitor_hour
        self.per_address_hour = per_address_hour
        self.per_day = per_day
        self._lock = threading.Lock()
        self._day: deque[float] = deque(sorted(started))
        self._recent: dict[tuple[str, ...], deque[float]] = {}  # by (address,) and (address, session)

    def _forget_yesterday(self, moment: float) -> None:
        while self._day and self._day[0] <= moment - DAY:
            self._day.popleft()

    def phone_refusal(self) -> bool:
        """Count one new phone call against the day, or say it cannot be taken. Every phone call
        reaches us from Twilio, so the caps on a visitor and an address mean nothing here."""
        with self._lock:
            moment = now()
            self._forget_yesterday(moment)
            if len(self._day) >= self.per_day:
                return True
            self._day.append(moment)
            return False

    def refusal(self, session: str, ip: str) -> str | None:
        """Count one new call, or say why it cannot be made."""
        with self._lock:
            moment = now()
            self._forget_yesterday(moment)
            for key, times in list(self._recent.items()):
                while times and times[0] <= moment - HOUR:
                    times.popleft()
                if not times:
                    del self._recent[key]
            caps = {(ip, session): self.per_visitor_hour, (ip,): self.per_address_hour}
            if len(self._recent.get((ip, session), ())) >= self.per_visitor_hour:
                return f"You have made all the calls allowed in an hour. Please try again later, or {SCRIPTED_DEMO}"
            if len(self._day) >= self.per_day:
                return f"Kavalis has taken all the calls it can today. Please try again tomorrow, or {SCRIPTED_DEMO}"
            if len(self._recent.get((ip,), ())) >= self.per_address_hour:
                return f"Too many calls from your network. Please try again in an hour, or {SCRIPTED_DEMO}"
            for key in caps:
                self._recent.setdefault(key, deque()).append(moment)
            self._day.append(moment)
            return None
