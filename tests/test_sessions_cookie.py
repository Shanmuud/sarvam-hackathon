"""The kavalis_session cookie, and the current_session dependency other routers import."""
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

from server import sessions
from server.app import create_app


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    """An app with a route that echoes the caller's session, built with these environment variables."""
    def make(**env):
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        app = create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web")

        @app.get("/api/demo/whoami")
        def whoami(session: str = Depends(sessions.current_session)):
            return {"session": session}

        # The static mount at "/" would swallow a route added after it.
        app.router.routes.insert(0, app.router.routes.pop())
        return app

    return make


def whoami(client, **kwargs) -> str:
    return client.get("/api/demo/whoami", **kwargs).json()["session"]


def test_first_contact_gets_an_opaque_http_only_cookie(make_app):
    response = TestClient(make_app()).get("/api/calls")
    cookie = response.headers["set-cookie"]
    name, _, rest = cookie.partition("=")
    token, _, attributes = rest.partition("; ")
    assert name == "kavalis_session"
    assert len(token) == 43
    assert attributes.split("; ") == ["Path=/", "HttpOnly", "SameSite=Lax"]


def test_the_cookie_is_issued_on_pages_too(make_app, tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<p>hi</p>", encoding="utf-8")
    assert "kavalis_session=" in TestClient(make_app()).get("/").headers["set-cookie"]


def test_the_same_cookie_is_the_same_session(make_app):
    client = TestClient(make_app())
    first = whoami(client)
    again = client.get("/api/demo/whoami")
    assert again.json()["session"] == first
    assert "set-cookie" not in again.headers


def test_different_visitors_get_different_sessions(make_app):
    app = make_app()
    assert whoami(TestClient(app)) != whoami(TestClient(app))


def test_the_session_id_is_not_the_cookie_itself(make_app):
    client = TestClient(make_app())
    session = whoami(client)
    assert client.cookies["kavalis_session"] not in session
    assert session.isalnum()  # it names a file


@pytest.mark.parametrize("forged", ["short", "../" * 14 + "x", "a" * 44])
def test_a_cookie_the_server_could_not_have_issued_is_replaced(make_app, forged):
    client = TestClient(make_app())
    response = client.get("/api/calls", headers={"Cookie": f"kavalis_session={forged}"})
    assert "kavalis_session=" in response.headers["set-cookie"]
    assert forged not in response.headers["set-cookie"]


def test_the_cookie_is_secure_over_https(make_app):
    client = TestClient(make_app(), base_url="https://testserver")
    assert client.get("/api/calls").headers["set-cookie"].endswith("; Secure")


@pytest.mark.parametrize("trust, secure", [("1", True), ("0", False)])
def test_a_proxys_https_is_believed_only_when_the_proxy_is_trusted(make_app, trust, secure):
    client = TestClient(make_app(KAVALIS_TRUST_PROXY=trust))
    cookie = client.get("/api/calls", headers={"X-Forwarded-Proto": "https"}).headers["set-cookie"]
    assert cookie.endswith("; Secure") is secure
