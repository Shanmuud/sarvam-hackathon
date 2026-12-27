"""Who may use the API, and how often a new call may be started."""
import hmac
import re
import threading
import time
from collections import deque
from urllib.parse import parse_qs

from starlette.responses import JSONResponse

now = time.time  # replaced in tests

HOUR = 3600
DAY = 24 * HOUR
# What a caller needs: everything else under /api/ belongs to the owner.
CALLER_POSTS = re.compile(r"/api/calls(/[^/]+/(turn|end))?")
EVENTS_PATH = "/api/events"  # EventSource cannot send headers, so this one takes ?token=


def _is_public(method: str, path: str) -> bool:
    return path.startswith("/api/demo/") or (method == "POST" and bool(CALLER_POSTS.fullmatch(path)))


def _route_path(scope) -> str:
    """The path the router will match, without the prefix the app is served under."""
    root = scope.get("root_path", "")
    return re.sub(r"^" + re.escape(root) + r"(?=/|$)", "", scope["path"])


def from_owner(headers: list[tuple[bytes, bytes]], token: str) -> bool:
    """True if the request's X-Owner-Token header holds the owner's token."""
    return _matches((value for name, value in headers if name == b"x-owner-token"), token.encode("utf-8"))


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
                if not self._has_token(scope, path):
                    return await self._refuse(scope, receive, send)
        await self.app(scope, receive, send)

    def _has_token(self, scope, path: str) -> bool:
        if from_owner(scope["headers"], self.token):
            return True
        if path != EVENTS_PATH:
            return False
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        return _matches((value.encode("utf-8") for value in query.get("token", [])), self.token.encode("utf-8"))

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
    """New calls spend credits: so many per address per hour, so many in all per day.

    Kept in memory. The day's count is restored from the stored calls after a restart.
    """

    def __init__(self, per_ip_hour: int, per_day: int, started: list[float]):
        self.per_ip_hour = per_ip_hour
        self.per_day = per_day
        self._lock = threading.Lock()
        self._day: deque[float] = deque(sorted(started))
        self._by_ip: dict[str, deque[float]] = {}

    def refusal(self, ip: str) -> str | None:
        """Count one new call, or say why it cannot be made."""
        with self._lock:
            moment = now()
            while self._day and self._day[0] <= moment - DAY:
                self._day.popleft()
            recent = self._by_ip.setdefault(ip, deque())
            while recent and recent[0] <= moment - HOUR:
                recent.popleft()
            if len(recent) >= self.per_ip_hour:
                return "Too many calls from here. Please try again in an hour."
            if len(self._day) >= self.per_day:
                return "Kavalis has taken all the calls it can today. Please try again tomorrow."
            recent.append(moment)
            self._day.append(moment)
            return None
