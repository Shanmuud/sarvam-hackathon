"""The landing page at / and the side-by-side demo at /demo/, as the app serves them."""
import re

import pytest
from fastapi.testclient import TestClient

from server.app import create_app


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(data_dir=tmp_path))


def page(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return response.text


@pytest.mark.parametrize("target", ["/demo/", "/caller/", "/dashboard/"])
def test_landing_page_links_to_each_screen(client, target):
    assert f'href="{target}"' in page(client, "/")


def test_demo_frames_the_caller_and_the_dashboard_with_labels(client):
    html = page(client, "/demo/")

    frames = re.findall(r"<iframe[^>]*>", html)
    assert [re.search(r'data-src="([^"]+)"', f).group(1) for f in frames] == ["/caller/", "/dashboard/"]
    assert all('title="' in f for f in frames)
    assert "Caller (scammer)" in html and "Your phone" in html


def test_demo_has_a_labelled_mock_switch(client):
    assert re.search(r'<button[^>]*role="switch"[^>]*aria-checked="false"', page(client, "/demo/"))


@pytest.mark.parametrize("path", ["/", "/demo/"])
def test_every_local_file_a_page_asks_for_is_served(client, path):
    urls = re.findall(r'(?:<link[^>]*href|<script[^>]*src)="(?!data:)([^"]+)"', page(client, path))

    assert urls, "the page should load its own stylesheet"
    for url in urls:
        assert client.get(url if url.startswith("/") else path + url).status_code == 200, url
