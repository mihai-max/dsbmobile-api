"""Web setup: env-file handling and the /setup endpoints (offline)."""

from __future__ import annotations

import os
import stat

import pytest
from fastapi.testclient import TestClient

from dsbmobile.envfile import format_value, read_env_file, update_env_file
from dsbmobile.server import create_app
from test_archive import Source


@pytest.mark.parametrize("value", [
    "123456", "VertretungsPlan", "with space", "hash#tag", "dollar$HOME", "it's",
    "it's $HOME", 'quote"d', "back\\slash", "äöü ß", "",
])
def test_env_value_round_trip(tmp_path, value):
    path = tmp_path / ".env"
    update_env_file(path, {"DSB_PASSWORD": value})
    assert read_env_file(path)["DSB_PASSWORD"] == value


def test_env_rejects_line_breaks():
    with pytest.raises(ValueError):
        format_value("two\nlines")


def test_update_keeps_other_lines(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# my settings\nDSB_ARCHIVE_INTERVAL=600\nDSB_USERNAME=\nOTHER=x  # note\n")
    update_env_file(path, {"DSB_USERNAME": "user", "DSB_PASSWORD": "p w"})
    text = path.read_text()
    assert text.startswith("# my settings\nDSB_ARCHIVE_INTERVAL=600\nDSB_USERNAME=user\n")
    assert read_env_file(path) == {
        "DSB_ARCHIVE_INTERVAL": "600", "DSB_USERNAME": "user", "OTHER": "x", "DSB_PASSWORD": "p w",
    }
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.fixture
def setup_app(tmp_path, monkeypatch):
    monkeypatch.delenv("DSB_USERNAME", raising=False)
    monkeypatch.delenv("DSB_PASSWORD", raising=False)
    source = Source()
    env_path = tmp_path / "config" / ".env"

    def make():
        return TestClient(create_app(
            client_factory=lambda u, p: source.client(u, p),
            archive_dir=tmp_path / "archive", archive_interval=0, env_file=env_path,
        ))
    return make, env_path


def test_setup_flow(setup_app):
    make, env_path = setup_app
    http = make()
    state = http.get("/setup").json()
    assert state["configured"] is False and state["env_file"].endswith(".env")
    assert http.get("/plans").status_code == 401

    r = http.post("/setup", json={"username": "user", "password": "wrong"})
    assert r.status_code == 400 and "www-authenticate" not in r.headers
    assert not env_path.exists()

    r = http.post("/setup", json={"username": " user ", "password": "pw"})
    assert r.status_code == 201 and r.json()["archiving"] is True
    assert read_env_file(env_path) == {"DSB_USERNAME": "user", "DSB_PASSWORD": "pw"}
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600
    assert os.environ["DSB_USERNAME"] == "user"

    assert http.get("/setup").json()["configured"] is True
    assert http.get("/plans").status_code == 200
    assert http.get("/archive/status").json()["collecting"] is True
    assert http.post("/setup", json={"username": "x", "password": "y"}).status_code == 409


def test_setup_is_read_back_on_restart(setup_app):
    make, env_path = setup_app
    make().post("/setup", json={"username": "user", "password": "pw"})
    del os.environ["DSB_USERNAME"], os.environ["DSB_PASSWORD"]

    http = make()                                    # a fresh start reads the file
    assert http.get("/setup").json()["configured"] is True
    assert http.get("/plans").status_code == 200


def test_environment_wins_over_file(setup_app, monkeypatch):
    make, env_path = setup_app
    env_path.parent.mkdir(parents=True)
    env_path.write_text("DSB_USERNAME=from-file\nDSB_PASSWORD=pw\n")
    monkeypatch.setenv("DSB_USERNAME", "user")
    make()
    assert os.environ["DSB_USERNAME"] == "user"


def test_setup_requires_json(setup_app):
    make, _ = setup_app
    http = make()
    r = http.post("/setup", content="username=user&password=pw",
                  headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415
    assert http.post("/setup", json={"username": "", "password": "pw"}).status_code == 422


def test_setup_reports_unreachable_dsb(tmp_path, monkeypatch):
    from dsbmobile import DSBClient
    from test_dsbmobile import FakeResponse, FakeSession

    monkeypatch.delenv("DSB_USERNAME", raising=False)
    monkeypatch.delenv("DSB_PASSWORD", raising=False)
    down = lambda u, p: DSBClient(u, p, session=FakeSession(lambda url, params: FakeResponse(status=503)))
    http = TestClient(create_app(client_factory=down, env_file=tmp_path / ".env"))
    assert http.post("/setup", json={"username": "u", "password": "p"}).status_code == 502
    assert not (tmp_path / ".env").exists()


def test_setup_reports_unwritable_file(setup_app, tmp_path):
    make, _ = setup_app
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    http = TestClient(create_app(
        client_factory=lambda u, p: Source().client(u, p), env_file=blocker / ".env",
    ))
    r = http.post("/setup", json={"username": "user", "password": "pw"})
    assert r.status_code == 500 and "could not write" in r.json()["detail"]
    assert "DSB_USERNAME" not in os.environ
