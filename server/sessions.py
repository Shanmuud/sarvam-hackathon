"""Each visitor sees only their own calls: an opaque cookie tells visitors apart.

Routes take the visitor with `session: str = Depends(current_session)`.
"""
import hashlib
import re
import secrets

from fastapi import Request
from starlette.requests import HTTPConnection

COOKIE = "kavalis_session"
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")  # what token_urlsafe(32) gives
SCOPE_KEY = "kavalis_session_id"


def session_id(token: str) -> str:
    """What the server stores for a cookie: a hash, so that stored or logged ids open nothing."""
    return hashlib.sha256(token.encode("ascii")).hexdigest()[:32]


def current_session(request: Request) -> str:
    """The session id of whoever sent this request."""
    return request.scope[SCOPE_KEY]


def _is_https(scope, headers, trust_proxy: bool) -> bool:
    if scope.get("scheme") == "https":
        return True
    return trust_proxy and "https" in headers.get("x-forwarded-proto", "")


class SessionCookie:
    """Names the visitor of every request, and gives a new one the cookie on its first answer.

    Pages get it too, so the frames of /demo/ already share one when they first ask the API.
    Nothing is kept on the server until a call is saved.
    """

    def __init__(self, app, trust_proxy: bool = False):
        self.app = app
        self.trust_proxy = trust_proxy

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        connection = HTTPConnection(scope)
        token = connection.cookies.get(COOKIE, "")
        fresh = not TOKEN.fullmatch(token)
        if fresh:
            token = secrets.token_urlsafe(32)
        scope[SCOPE_KEY] = session_id(token)
        if not fresh:
            return await self.app(scope, receive, send)

        cookie = f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax"
        if _is_https(scope, connection.headers, self.trust_proxy):
            cookie += "; Secure"

        async def send_with_cookie(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message.get("headers", []), (b"set-cookie", cookie.encode("ascii"))]
            await send(message)

        await self.app(scope, receive, send_with_cookie)
