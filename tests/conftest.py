"""Settings in the developer's shell must not change what the tests check, and faking Sarvam is one patch."""
import os

import pytest
import requests

from server import sarvam


@pytest.fixture(autouse=True)
def no_ambient_settings(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("HAANJI_", "KAVALIS_")):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def faking_requests_post_fakes_sarvam_too(monkeypatch):
    """The app posts through a shared session. A test that replaces requests.post means that as well."""
    real_post, session_post = requests.post, sarvam._session.post

    def post(url, **kwargs):
        send = session_post if requests.post is real_post else requests.post
        return send(url, **kwargs)

    monkeypatch.setattr(sarvam._session, "post", post)
