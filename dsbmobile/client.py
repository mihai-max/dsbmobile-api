"""Client for the DSBmobile mobile API (mobileapi.dsbcontrol.de)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import requests

from .models import (
    NewsItem,
    Page,
    Plan,
    UntisDay,
    classify,
    file_extension,
    parse_dsb_date,
    slugify,
)
from .untis import merge_days, parse_untis_html

API_BASE = "https://mobileapi.dsbcontrol.de"

# Identify as the official Android app; the API checks the bundle id.
DEFAULT_APP = {
    "bundleid": "de.heinekingmedia.dsbmobile",
    "appversion": "35",
    "osversion": "22",
    "pushid": "",
}

# The API answers an unknown/expired token with an empty list rather than an
# error. A token younger than this is trusted, so an empty answer is genuine.
TOKEN_TRUST_SECONDS = 60


class DSBError(Exception):
    """DSBmobile returned something unexpected or could not be reached."""


class AuthenticationError(DSBError):
    """Username or password rejected by DSBmobile."""


class DSBClient:
    """Log in to DSBmobile and pull plans, documents and news.

    >>> dsb = DSBClient("your-username", "your-password")
    >>> for plan in dsb.plans():
    ...     print(plan.title, [p.url for p in plan.pages])
    """

    def __init__(
        self,
        username: str,
        password: str,
        *,
        session: requests.Session | None = None,
        timeout: float = 15.0,
        api_base: str = API_BASE,
    ) -> None:
        self.username = str(username)
        self._password = str(password)
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", "dsbmobile-python/1.0")
        self.timeout = timeout
        self.api_base = api_base.rstrip("/")
        self._token: str | None = None
        self._token_time = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ auth
    def login(self) -> str:
        """Fetch a fresh auth token. Raises AuthenticationError on bad creds."""
        params = {**DEFAULT_APP, "user": self.username, "password": self._password}
        try:
            r = self.session.get(
                f"{self.api_base}/authid", params=params, timeout=self.timeout
            )
        except requests.RequestException as e:
            raise DSBError(f"DSBmobile unreachable: {e}") from e
        if r.status_code != 200:
            raise DSBError(f"login failed: HTTP {r.status_code}")
        try:
            token = r.json()
        except ValueError as e:
            raise DSBError("login failed: response was not JSON") from e
        if not isinstance(token, str) or not token.strip():
            raise AuthenticationError("DSBmobile rejected the username or password")
        with self._lock:
            self._token = token
            self._token_time = time.monotonic()
        return token

    @property
    def token(self) -> str:
        with self._lock:
            token = self._token
        return token or self.login()

    def _api(self, endpoint: str) -> list[dict[str, Any]]:
        """Call a token-protected endpoint, re-logging in once if needed."""
        for attempt in range(2):
            token = self.token
            trusted = time.monotonic() - self._token_time < TOKEN_TRUST_SECONDS
            try:
                r = self.session.get(
                    f"{self.api_base}/{endpoint}",
                    params={"authid": token},
                    timeout=self.timeout,
                )
            except requests.RequestException as e:
                raise DSBError(f"DSBmobile unreachable: {e}") from e

            stale = r.status_code in (401, 403, 500)
            data: Any = None
            if r.status_code == 200:
                try:
                    data = r.json()
                except ValueError as e:
                    raise DSBError(f"{endpoint}: response was not JSON") from e
                stale = data == [] and not trusted
            if stale and attempt == 0:
                with self._lock:
                    self._token = None
                continue
            if r.status_code != 200:
                raise DSBError(f"{endpoint}: HTTP {r.status_code}")
            if not isinstance(data, list):
                raise DSBError(f"{endpoint}: unexpected response shape")
            return data
        raise DSBError(f"{endpoint}: failed after re-login")  # pragma: no cover

    # ------------------------------------------------------------- raw calls
    def raw_timetables(self) -> list[dict[str, Any]]:
        return self._api("dsbtimetables")

    def raw_documents(self) -> list[dict[str, Any]]:
        return self._api("dsbdocuments")

    def raw_news(self) -> list[dict[str, Any]]:
        return self._api("newstab")

    # ---------------------------------------------------------- typed calls
    def plans(self) -> list[Plan]:
        """All timetables / substitution plans, each with its pages."""
        return [_to_plan(item) for item in self.raw_timetables()]

    def documents(self) -> list[Plan]:
        """Documents section (same shape as plans; often PDFs or empty)."""
        return [_to_plan(item) for item in self.raw_documents()]

    def news(self) -> list[NewsItem]:
        return [
            NewsItem(
                id=item.get("Id", ""),
                title=item.get("Title", ""),
                text=(item.get("Detail") or "").strip(),
                date=parse_dsb_date(item.get("Date")),
            )
            for item in self.raw_news()
        ]

    def plan(self, key: str) -> Plan | None:
        """Find one plan by its stable key or full id."""
        return find_plan(self.plans(), key)

    # ------------------------------------------------------------ content
    def fetch(self, page: Page | str) -> tuple[bytes, str]:
        """Download a page's file. Returns (content, content_type)."""
        url = page.url if isinstance(page, Page) else page
        try:
            r = self.session.get(url, timeout=self.timeout)
        except requests.RequestException as e:
            raise DSBError(f"download failed: {e}") from e
        if r.status_code != 200:
            raise DSBError(f"download failed: HTTP {r.status_code} for {url}")
        ctype = r.headers.get("Content-Type", "application/octet-stream")
        return r.content, ctype

    def parse_plan(self, plan: Plan) -> list[UntisDay]:
        """Fetch and parse the HTML pages of an Untis plan into days.

        Image-only plans return []; check plan.kinds first.
        """
        days: list[UntisDay] = []
        for page in plan.pages:
            if page.kind == "html":
                content, _ = self.fetch(page)
                days.extend(parse_untis_html(content))
        return merge_days(days)

    def download_plans(self, dest: str | Path, plans: list[Plan] | None = None) -> list[Path]:
        """Save every page of every plan into dest. Returns written paths."""
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        written = []
        for plan in plans if plans is not None else self.plans():
            stamp = plan.updated.strftime("%Y-%m-%d_%H%M") if plan.updated else "undated"
            for page in plan.pages:
                content, _ = self.fetch(page)
                name = f"{stamp}_{slugify(plan.title)}_{page.index + 1:02d}"
                path = dest / (name + file_extension(page.url, page.kind))
                path.write_bytes(content)
                written.append(path)
        return written


def find_plan(plans: list[Plan], key: str) -> Plan | None:
    for plan in plans:
        if key in (plan.key, plan.id):
            return plan
    return None


def _to_plan(item: dict[str, Any]) -> Plan:
    item_id = item.get("Id", "")
    children = item.get("Childs") or []
    # A plan without children points straight at its single file.
    sources = children if children else ([item] if item.get("Detail") else [])
    pages = [
        Page(
            index=i,
            id=src.get("Id", ""),
            title=src.get("Title", ""),
            url=src.get("Detail", ""),
            kind=classify(src.get("Detail", ""), src.get("ConType")),
            updated=parse_dsb_date(src.get("Date")),
        )
        for i, src in enumerate(sources)
        if src.get("Detail")
    ]
    return Plan(
        key=item_id.split("_", 1)[0],
        id=item_id,
        title=item.get("Title", ""),
        updated=parse_dsb_date(item.get("Date")),
        pages=pages,
    )
