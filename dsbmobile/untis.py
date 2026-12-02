"""Parser for Untis "Monitor" substitution pages (subst_001.htm & co.).

Many schools upload these HTML pages to DSBmobile instead of images.
Layout per day: <div class="mon_title">, optional <table class="info">,
then <table class="mon_list">. One file can hold several days, and one day
can be split across several files ("Seite 1 / 2"); merge_days() joins those.
"""

from __future__ import annotations

import re
from datetime import date

from bs4 import BeautifulSoup, Tag

from .models import UntisDay

GROUP_KEY = "_group"  # set on rows that sit under an inline class header

_DATE_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
_PAGE_RE = re.compile(r"\(\s*Seite\s+\d+\s*/\s*\d+\s*\)", re.I)
_STAND_RE = re.compile(r"Stand:\s*([0-9.]+\s+[0-9:]+)")


def _text(el: Tag) -> str:
    return " ".join(el.get_text(" ", strip=True).replace("\xa0", " ").split())


def _has_class(el: Tag, name: str) -> bool:
    return name in (el.get("class") or [])


def _parse_date(title: str) -> date | None:
    m = _DATE_RE.search(title)
    if not m:
        return None
    d, mth, y = map(int, m.groups())
    try:
        return date(y, mth, d)
    except ValueError:
        return None


def _parse_info(table: Tag) -> list[list[str]]:
    rows = []
    for tr in table.find_all("tr"):
        cells = [_text(td) for td in tr.find_all("td")]
        if any(cells):
            rows.append(cells)
    return rows


def _parse_list(table: Tag) -> tuple[list[str], list[dict[str, str]]]:
    headers: list[str] = []
    rows: list[dict[str, str]] = []
    group: str | None = None
    for tr in table.find_all("tr"):
        ths = tr.find_all("th")
        if ths and not headers:
            headers = [_text(th) for th in ths]
            continue
        tds = tr.find_all("td")
        if not tds:
            continue
        if len(tds) == 1 and (
            _has_class(tds[0], "inline_header") or tds[0].get("colspan")
        ):
            group = _text(tds[0])
            continue
        values = [_text(td) for td in tds]
        if not headers:
            headers = [f"col{i + 1}" for i in range(len(values))]
        row = {
            (headers[i] if i < len(headers) else f"col{i + 1}"): v
            for i, v in enumerate(values)
        }
        if group is not None:
            row[GROUP_KEY] = group
        rows.append(row)
    return headers, rows


def parse_untis_html(html: bytes | str) -> list[UntisDay]:
    """Parse one Untis HTML file into its days. Returns [] if none found."""
    soup = BeautifulSoup(html, "html.parser")
    stand_match = _STAND_RE.search(soup.get_text(" "))
    stand = stand_match.group(1) if stand_match else None

    days: list[UntisDay] = []
    current: UntisDay | None = None
    for el in soup.find_all(["div", "table"]):
        if el.name == "div" and _has_class(el, "mon_title"):
            title = _PAGE_RE.sub("", _text(el)).strip()
            current = UntisDay(title=title, date=_parse_date(title), last_updated=stand)
            days.append(current)
        elif el.name == "table" and current is not None:
            if _has_class(el, "info"):
                current.info.extend(_parse_info(el))
            elif _has_class(el, "mon_list"):
                headers, rows = _parse_list(el)
                if headers and not current.headers:
                    current.headers = headers
                current.rows.extend(rows)
    return days


def merge_days(days: list[UntisDay]) -> list[UntisDay]:
    """Join days that were split over several pages, keeping order."""
    merged: dict[str, UntisDay] = {}
    for day in days:
        key = day.date.isoformat() if day.date else day.title
        if key not in merged:
            merged[key] = day
            continue
        target = merged[key]
        target.rows.extend(day.rows)
        for row in day.info:
            if row not in target.info:
                target.info.append(row)
        if not target.headers:
            target.headers = day.headers
    return list(merged.values())
