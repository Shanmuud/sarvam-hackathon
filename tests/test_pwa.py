"""Kavalis as an installable phone app: the manifest, its icons and the head of every page."""
import pathlib
import struct

import pytest
from fastapi.testclient import TestClient

from server.app import create_app

PAGES = ["/", "/caller/", "/demo/", "/shield/", "/dashboard/"]


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(data_dir=tmp_path))


def fetch(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return response


def manifest(client) -> dict:
    response = fetch(client, "/manifest.webmanifest")
    assert response.headers["content-type"].startswith("application/manifest+json")
    return response.json()


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_the_manifest_names_the_app_and_opens_the_dashboard(client):
    found = manifest(client)
    assert found["name"] == found["short_name"] == "Kavalis"
    assert (found["start_url"], found["scope"], found["display"]) == ("/dashboard/", "/", "standalone")
    # --bg of the design tokens in demo/tokens.css
    assert found["theme_color"] == found["background_color"] == "#07151a"
    assert "--bg: #07151a;" in fetch(client, "/demo/tokens.css").text


def test_every_icon_of_the_manifest_is_served_at_its_size(client):
    icons = manifest(client)["icons"]
    found = {(icon["sizes"], icon.get("purpose", "any")) for icon in icons}
    assert found == {("any", "any"), ("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")}
    for icon in icons:
        response = fetch(client, icon["src"])
        assert response.headers["content-type"].startswith(icon["type"])
        if icon["type"] == "image/png":
            assert "x".join(map(str, png_size(response.content))) == icon["sizes"]


def test_the_svg_icon_is_the_k_mark(client):
    original = pathlib.Path(__file__).resolve().parents[1] / "assets" / "icon.svg"
    assert fetch(client, "/icons/icon.svg").content.split() == original.read_bytes().split()


def test_the_apple_touch_icon_is_180_pixels(client):
    assert png_size(fetch(client, "/icons/apple-touch-icon.png").content) == (180, 180)


@pytest.mark.parametrize("path", PAGES)
def test_every_page_is_installable(client, path):
    head = fetch(client, path).text.split("</head>")[0]
    for tag in (
        '<link rel="manifest" href="/manifest.webmanifest">',
        '<meta name="theme-color"',
        '<meta name="apple-mobile-web-app-capable" content="yes">',
        '<meta name="apple-mobile-web-app-title" content="Kavalis">',
        '<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">',
        '<script src="/pwa.js" defer></script>',
    ):
        assert head.count(tag) == 1, tag


def test_the_worker_is_served_from_the_root_so_it_covers_every_page(client):
    assert "javascript" in fetch(client, "/sw.js").headers["content-type"]
    assert "/sw.js" in fetch(client, "/pwa.js").text
    fetch(client, "/offline.html")
