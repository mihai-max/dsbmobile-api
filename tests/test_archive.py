"""Archive and web UI tests (offline, HTTP mocked)."""

from __future__ import annotations

import copy
from datetime import date

import pytest

from dsbmobile import DSBClient
from dsbmobile.archive import Archive, Archiver
from test_dsbmobile import FIXTURES, TIMETABLES, FakeResponse, FakeSession, api


class Source:
    """A fake DSBmobile whose plans and page contents can change between checks."""

    def __init__(self):
        self.timetables = copy.deepcopy(TIMETABLES)
        self.jpeg = b"JPEG"
        self.html = (FIXTURES / "subst_001.htm").read_bytes()
        self.base = api(timetables=self.timetables)

    def handler(self, url, params):
        if url.endswith(".jpg?123"):
            return FakeResponse(content=self.jpeg, headers={"Content-Type": "image/jpeg"})
        if url.endswith("subst_001.htm"):
            return FakeResponse(content=self.html, headers={"Content-Type": "text/html"})
        return self.base(url, params)

    def reupload(self, index, new_id, when="02.12.2026 09:15"):
        plan = self.timetables[index]
        plan["Id"] = plan["Id"].split("_")[0] + "_" + new_id
        plan["Date"] = when

    def client(self, user="your-username", pw="pw"):
        return DSBClient(user, pw, session=FakeSession(self.handler))


@pytest.fixture
def source():
    return Source()


def test_archiver_stores_by_upload_date(tmp_path, source):
    archive = Archive(tmp_path)
    added = Archiver(source.client(), archive).run_once()
    assert [m["date"] for m in added] == ["2026-12-02", "2026-12-01"]

    snap = added[0]
    assert snap["snapshot"] == "0740_sektor-2-schueler-morgen_a1b2c3d4"
    folder = tmp_path / "2026-12-02" / snap["snapshot"]
    assert (folder / "page_01.jpg").read_bytes() == b"JPEG"
    assert (folder / "page_02.jpg").exists()
    assert not (folder / "table.json").exists()

    untis = added[1]
    assert untis["kinds"] == ["html"]
    assert untis["covers"] == ["2026-12-02", "2026-12-03"]
    assert archive.table("2026-12-01", untis["snapshot"])[0]["rows"][0]["Fach"] == "D"

    assert archive.dates() == [
        {"date": "2026-12-01", "snapshots": 1},
        {"date": "2026-12-02", "snapshots": 1},
    ]
    assert archive.dates("2026-11") == []
    path, ctype = archive.page_file("2026-12-02", snap["snapshot"], 1)
    assert path.name == "page_02.jpg" and ctype == "image/jpeg"
    assert archive.count() == 2


def test_unchanged_reupload_is_not_stored_again(tmp_path, source):
    archive = Archive(tmp_path)
    archiver = Archiver(source.client(), archive)
    archiver.run_once()
    assert archiver.run_once() == []          # same ids: nothing even downloaded

    source.reupload(0, "999")                 # new id, same bytes
    assert archiver.run_once() == []
    assert archive.count() == 2

    source.jpeg = b"JPEG v2"                  # new id, new bytes
    source.reupload(0, "1000", when="02.12.2026 10:05")
    added = archiver.run_once()
    assert [m["snapshot"] for m in added] == ["1005_sektor-2-schueler-morgen_a1b2c3d4"]
    assert [s["updated"][11:16] for s in archive.snapshots("2026-12-02")] == ["07:40", "10:05"]


def test_untis_stand_change_alone_is_not_a_new_version(tmp_path, source):
    archive = Archive(tmp_path)
    archiver = Archiver(source.client(), archive)
    archiver.run_once()

    source.html = source.html.replace(b"Stand: 01.12.2026 14:22", b"Stand: 01.12.2026 15:00")
    source.reupload(1, "2", when="01.12.2026 15:00")
    assert archiver.run_once() == []

    source.html = source.html.replace(b"bitte ganze", b"nur Gruppe A")
    source.reupload(1, "3", when="01.12.2026 15:30")
    assert len(archiver.run_once()) == 1
    assert archive.count() == 3


def test_state_survives_restart(tmp_path, source):
    Archiver(source.client(), Archive(tmp_path)).run_once()
    source.reupload(0, "777")
    assert Archiver(source.client(), Archive(tmp_path)).run_once() == []


def test_prune(tmp_path, source):
    archive = Archive(tmp_path)
    Archiver(source.client(), archive).run_once()
    assert archive.prune(1, today=date(2026, 12, 2)) == ["2026-12-01"]
    assert [d["date"] for d in archive.dates()] == ["2026-12-02"]
    assert archive.prune(0) == []


def test_bad_names_are_refused(tmp_path, source):
    archive = Archive(tmp_path)
    Archiver(source.client(), archive).run_once()
    assert archive.snapshots("../etc") == []
    assert archive.snapshot("2026-12-02", "..") is None
    assert archive.page_file("2026-12-02", "../2026-12-01", 0) is None


def test_failed_run_is_recorded(tmp_path):
    def down(url, params):
        return FakeResponse(status=503)
    archiver = Archiver(DSBClient("u", "p", session=FakeSession(down)), Archive(tmp_path))
    with pytest.raises(Exception):
        archiver.run_once()
    assert "HTTP 503" in archiver.last_error and archiver.last_run is not None


# ------------------------------------------------------------------ server
@pytest.fixture
def http(tmp_path, source, monkeypatch):
    from fastapi.testclient import TestClient
    from dsbmobile.server import create_app

    monkeypatch.setenv("DSB_USERNAME", "your-username")
    monkeypatch.setenv("DSB_PASSWORD", "pw")
    app = create_app(
        client_factory=lambda u, p: source.client(u, p),
        cache_seconds=60,
        archive_dir=tmp_path,
        archive_interval=0,          # no background thread in tests
    )
    return TestClient(app)


def test_archive_endpoints(http):
    status = http.get("/archive/status").json()
    assert status["enabled"] and status["collecting"] and status["snapshots"] == 0

    added = http.post("/archive/run").json()["added"]
    assert len(added) == 2
    assert http.post("/archive/run").json()["added"] == []

    assert http.get("/archive/dates").json() == [
        {"date": "2026-12-01", "snapshots": 1},
        {"date": "2026-12-02", "snapshots": 1},
    ]
    assert http.get("/archive/dates?month=2026-12").status_code == 200
    assert http.get("/archive/dates?month=12-2026").status_code == 422

    day = http.get("/archive/2026-12-02").json()
    snap = day["snapshots"][0]
    assert "fingerprint" not in snap and "table_url" not in snap
    assert snap["pages"][1]["archive_url"] == f"/archive/2026-12-02/{snap['snapshot']}/pages/1"

    r = http.get(snap["pages"][0]["archive_url"])
    assert r.status_code == 200 and r.content == b"JPEG" and r.headers["content-type"] == "image/jpeg"
    assert "immutable" in r.headers["cache-control"]
    assert http.get(f"/archive/2026-12-02/{snap['snapshot']}/pages/9").status_code == 404
    assert http.get(f"/archive/2026-12-02/{snap['snapshot']}/table").status_code == 422

    untis = http.get("/archive/2026-12-01").json()["snapshots"][0]
    table = http.get(untis["table_url"]).json()
    assert table["days"][1]["rows"][0]["Stunde"] == "3 - 4"

    assert http.get("/archive/2026-12-24").json() == {"date": "2026-12-24", "snapshots": []}
    assert http.get("/archive/2026-12-02/nope").status_code == 404
    assert http.get("/archive/2026-12-02/..%2F..%2Fstate.json").status_code in (404, 422)
    assert http.get("/archive/not-a-date").status_code in (404, 422)
    assert http.get("/archive/status").json()["last_run"] is not None


def test_archive_off(monkeypatch):
    from fastapi.testclient import TestClient
    from dsbmobile.server import create_app

    monkeypatch.delenv("DSB_ARCHIVE_DIR", raising=False)
    http = TestClient(create_app(client_factory=lambda u, p: Source().client(u, p)))
    assert http.get("/archive/status").json()["enabled"] is False
    assert http.get("/archive/dates").status_code == 404
    assert http.post("/archive/run").status_code == 404


def test_archive_without_account(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from dsbmobile.server import create_app

    monkeypatch.delenv("DSB_USERNAME", raising=False)
    monkeypatch.delenv("DSB_PASSWORD", raising=False)
    http = TestClient(create_app(client_factory=lambda u, p: Source().client(u, p), archive_dir=tmp_path))
    assert http.get("/archive/status").json()["collecting"] is False
    assert http.post("/archive/run").status_code == 409
    assert http.get("/archive/dates").json() == []


def test_web_ui_is_served(http):
    r = http.get("/")
    assert r.status_code == 200 and "Vertretungsplan" in r.text
    assert http.get("/ui/app.js").status_code == 200
    assert http.get("/ui/app.css").headers["content-type"].startswith("text/css")
