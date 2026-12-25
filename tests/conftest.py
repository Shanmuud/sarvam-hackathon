"""Settings in the developer's shell must not change what the tests check."""
import os

import pytest


@pytest.fixture(autouse=True)
def no_ambient_settings(monkeypatch):
    for name in list(os.environ):
        if name.startswith("HAANJI_"):
            monkeypatch.delenv(name)
