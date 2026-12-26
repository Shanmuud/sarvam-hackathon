"""The product is Kavalis; "Haan ji" stays only where it is ordinary Hindi."""
import pathlib
import subprocess

import pytest
from fastapi.testclient import TestClient

from server.app import create_app
from tests.test_app import fake, start  # noqa: F401  (fake is a fixture)

ROOT = pathlib.Path(__file__).resolve().parent.parent
TAGLINE = "Kavalis — AI call shield for Indian families, powered by Sarvam AI."
# Old brand: the name, the "HJ" logo (plain and inside the favicon's data URL) and the logger.
OLD = ("Haan Ji", ">HJ<", ">हाँ<", "%3EHJ%3C", 'getLogger("haanji")', "haan-ji")


def test_no_tracked_file_still_uses_the_old_brand():
    listed = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    paths = [ROOT / name for name in listed.decode().split("\0") if name]
    this_file = pathlib.Path(__file__).resolve()

    found = [
        f"{path.relative_to(ROOT)}: {old}"
        for path in paths
        if path.suffix in {".py", ".js", ".html", ".css", ".md", ".svg", ".example"} and path != this_file
        for old in OLD
        if old in path.read_text(encoding="utf-8")
    ]

    assert found == []


@pytest.mark.parametrize("name", ["README.md", "web/index.html"])
def test_the_tagline_is_on_the_front_door(name):
    assert TAGLINE in (ROOT / name).read_text(encoding="utf-8")


def app_client(tmp_path):
    return TestClient(create_app(data_dir=tmp_path / "data", web_dir=tmp_path / "web"))


def test_a_kavalis_setting_is_read_before_the_haanji_one(tmp_path, monkeypatch):
    monkeypatch.setenv("HAANJI_OWNER_TOKEN", "old")
    monkeypatch.setenv("KAVALIS_OWNER_TOKEN", "new")
    client = app_client(tmp_path)

    assert client.get("/api/calls", headers={"X-Owner-Token": "new"}).status_code == 200
    assert client.get("/api/calls", headers={"X-Owner-Token": "old"}).status_code == 401


def test_a_haanji_setting_still_works(tmp_path, monkeypatch):
    monkeypatch.setenv("HAANJI_OWNER_TOKEN", "old")
    client = app_client(tmp_path)

    assert client.get("/api/calls", headers={"X-Owner-Token": "old"}).status_code == 200
    assert client.get("/api/calls").status_code == 401


def test_the_data_directory_can_be_set_by_the_new_name(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("KAVALIS_DATA_DIR", str(tmp_path / "kept"))
    before = TestClient(create_app(web_dir=tmp_path / "web"))
    call_id = start(before)["call_id"]

    after = TestClient(create_app(web_dir=tmp_path / "web"))
    after.cookies = before.cookies

    assert list((tmp_path / "kept" / "sessions").glob("*.json"))
    assert after.get(f"/api/calls/{call_id}").status_code == 200


def test_the_mock_hang_up_line_does_not_claim_a_report():
    mock = (ROOT / "web" / "dashboard" / "mock.js").read_text(encoding="utf-8")

    assert "report chestunnamu" not in mock
