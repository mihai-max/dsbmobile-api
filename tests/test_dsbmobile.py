"""Offline tests (HTTP mocked). Set DSB_LIVE=1 to also hit the real API."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest

from dsbmobile import AuthenticationError, DSBClient, DSBError, parse_untis_html
from dsbmobile.untis import GROUP_KEY, merge_days

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "00000000-0000-4000-8000-000000000000"

TIMETABLES = [
    {
        "Id": "a1b2c3d4-0000-4000-8000-000000000002_639317940547030000",
        "Date": "02.12.2026 07:40",
        "Title": "Sektor 2 - schüler-morgen",
        "Detail": "",
        "ConType": 2,
        "Childs": [
            {"Id": "a_1", "Date": "02.12.2026 07:40", "Title": "morgen",
             "Detail": "https://light.example/x/plan_000.jpg?123", "ConType": 4},
            {"Id": "a_2", "Date": "02.12.2026 07:40", "Title": "morgen",
             "Detail": "https://light.example/x/plan_001.jpg?123", "ConType": 4},
        ],
    },
    {
        "Id": "aaaa-html_1", "Date": "01.12.2026 14:22", "Title": "Untis heute",
        "Detail": "", "ConType": 2,
        "Childs": [{"Id": "h_1", "Date": "01.12.2026 14:22", "Title": "heute",
                    "Detail": "https://light.example/y/subst_001.htm", "ConType": 6}],
    },
]


class FakeResponse:
    def __init__(self, status=200, json_data=None, content=b"", headers=None):
        self.status_code = status
        self._json = json_data
        self.content = content
        self.headers = headers or {}

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class FakeSession:
    """Routes GETs to a handler and records the calls."""

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, dict]] = []
        self.headers: dict = {}

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        return self.handler(url, params or {})


def api(timetables=TIMETABLES, token=TOKEN, password="pw"):
    def handler(url, params):
        if url.endswith("/authid"):
            return FakeResponse(json_data=token if params["password"] == password else "")
        if url.endswith("/dsbtimetables"):
            return FakeResponse(json_data=timetables if params["authid"] == token else [])
        if url.endswith("/newstab"):
            return FakeResponse(json_data=[{"Id": "n", "Date": "07.10.2025 13:08",
                                            "Title": "Hi", "Detail": "Text\n"}])
        if url.endswith("/dsbdocuments"):
            return FakeResponse(json_data=[])
        if url.endswith(".jpg?123"):
            return FakeResponse(content=b"JPEG", headers={"Content-Type": "image/jpeg"})
        if url.endswith("subst_001.htm"):
            return FakeResponse(content=(FIXTURES / "subst_001.htm").read_bytes(),
                                headers={"Content-Type": "text/html"})
        return FakeResponse(status=404)
    return handler


def make_client(**kw):
    s = FakeSession(api(**kw))
    return DSBClient("user", "pw", session=s), s


# ------------------------------------------------------------------ client
def test_login_and_plans():
    dsb, _ = make_client()
    plans = dsb.plans()
    assert [p.title for p in plans] == ["Sektor 2 - schüler-morgen", "Untis heute"]
    morgen = plans[0]
    assert morgen.key == "a1b2c3d4-0000-4000-8000-000000000002"
    assert [p.kind for p in morgen.pages] == ["image", "image"]
    assert morgen.updated.isoformat() == "2026-12-02T07:40:00+01:00"
    assert plans[1].kinds == {"html"}


def test_bad_password_raises():
    s = FakeSession(api())
    with pytest.raises(AuthenticationError):
        DSBClient("user", "wrong", session=s).plans()


def test_stale_token_triggers_relogin():
    dsb, s = make_client()
    dsb._token, dsb._token_time = "expired-token", 0.0  # old, untrusted
    assert len(dsb.plans()) == 2
    endpoints = [u.rsplit("/", 1)[1] for u, _ in s.calls]
    assert endpoints == ["dsbtimetables", "authid", "dsbtimetables"]


def test_server_error_triggers_relogin_then_fails():
    def handler(url, params):
        if url.endswith("/authid"):
            return FakeResponse(json_data=TOKEN)
        return FakeResponse(status=500, json_data={"Message": "An error has occurred."})
    dsb = DSBClient("u", "p", session=FakeSession(handler))
    with pytest.raises(DSBError, match="HTTP 500"):
        dsb.plans()


def test_genuinely_empty_list_with_fresh_token():
    dsb, s = make_client()
    assert dsb.documents() == []
    assert sum(u.endswith("/authid") for u, _ in s.calls) == 1


def test_news_and_fetch_and_download(tmp_path):
    dsb, _ = make_client()
    assert dsb.news()[0].text == "Text"
    plan = dsb.plans()[0]
    assert dsb.fetch(plan.pages[0]) == (b"JPEG", "image/jpeg")
    paths = dsb.download_plans(tmp_path, [plan])
    assert [p.name for p in paths] == [
        "2026-12-02_0740_sektor-2-schueler-morgen_01.jpg",
        "2026-12-02_0740_sektor-2-schueler-morgen_02.jpg",
    ]


def test_parse_plan_html():
    dsb, _ = make_client()
    days = dsb.parse_plan(dsb.plans()[1])
    assert [d.date for d in days] == [date(2026, 12, 2), date(2026, 12, 3)]


# ------------------------------------------------------------------- untis
def test_untis_parser():
    days = parse_untis_html((FIXTURES / "subst_001.htm").read_bytes())
    assert len(days) == 3  # day 1 split over two pages
    merged = merge_days(days)
    assert len(merged) == 2
    d = merged[0]
    assert d.title == "2.12.2026 Mittwoch, Woche A"
    assert d.last_updated == "01.12.2026 14:22"
    assert d.headers[:2] == ["Klasse(n)", "Stunde"]
    assert ["Abwesende Lehrer", "cut, dns (5-6), dor (5-6)"] in d.info
    assert ["WU Volleyball um 16:10"] in d.info
    assert [r["Klasse(n)"] for r in d.rows] == ["5a", "5a", "7b"]
    assert d.rows[0]["Vertretungs-Text"] == "bitte ganze Klasse"
    assert d.rows[1]["Vertretungs-Text"] == "entfällt"  # latin-1 decoded
    assert d.rows[0][GROUP_KEY] == "5a"
    assert d.rows[2]["Vertretungs-Text"] == ""
    assert merged[1].rows[0]["Stunde"] == "3 - 4"


def test_untis_parser_no_tables():
    assert parse_untis_html("<html><body>nothing</body></html>") == []


# ------------------------------------------------------------------ server
@pytest.fixture
def http():
    from fastapi.testclient import TestClient
    from dsbmobile.server import create_app

    def factory(user, pw):
        return DSBClient(user, pw, session=FakeSession(api()))
    return TestClient(create_app(client_factory=factory, cache_seconds=60))


def test_server_requires_auth(http, monkeypatch):
    monkeypatch.delenv("DSB_USERNAME", raising=False)
    r = http.get("/plans")
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    assert http.get("/plans", auth=("user", "wrong")).status_code == 401


def test_server_plans_pages_table(http):
    auth = ("user", "pw")
    plans = http.get("/plans", auth=auth).json()
    assert plans[0]["pages"][1]["proxy_url"] == f"/plans/{plans[0]['key']}/pages/1"
    assert http.get("/plans?q=untis", auth=auth).json()[0]["title"] == "Untis heute"
    r = http.get(plans[0]["pages"][0]["proxy_url"], auth=auth)
    assert r.status_code == 200 and r.content == b"JPEG"
    assert r.headers["content-type"] == "image/jpeg"
    assert http.get(f"/plans/{plans[0]['key']}/pages/5", auth=auth).status_code == 404
    assert http.get(f"/plans/{plans[0]['key']}/table", auth=auth).status_code == 422
    table = http.get(plans[1]["table_url"], auth=auth).json()
    assert table["days"][0]["rows"][0]["Fach"] == "D"
    assert http.get("/plans/missing", auth=auth).status_code == 404
    assert http.get("/news", auth=auth).json()[0]["title"] == "Hi"


def test_server_env_credentials(http, monkeypatch):
    monkeypatch.setenv("DSB_USERNAME", "user")
    monkeypatch.setenv("DSB_PASSWORD", "pw")
    assert http.get("/plans").status_code == 200


# -------------------------------------------------------------------- live
@pytest.mark.skipif(
    os.environ.get("DSB_LIVE") != "1"
    or not (os.environ.get("DSB_USERNAME") and os.environ.get("DSB_PASSWORD")),
    reason="set DSB_LIVE=1 and DSB_USERNAME / DSB_PASSWORD",
)
def test_live():
    dsb = DSBClient(os.environ["DSB_USERNAME"], os.environ["DSB_PASSWORD"])
    plans = dsb.plans()
    assert plans and all(p.pages for p in plans)
    content, ctype = dsb.fetch(plans[0].pages[0])
    assert content and ctype.startswith(("image/", "text/html", "application/pdf"))
    with pytest.raises(AuthenticationError):
        DSBClient(dsb.username, "definitely-wrong").login()
