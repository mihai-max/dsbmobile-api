"""Plain data classes returned by the client."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any, Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")

PageKind = Literal["image", "html", "pdf", "other"]

_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
_HTML_EXT = {".htm", ".html"}

# DSB "ConType" values seen in the wild. Only used as a fallback when the
# URL has no telling file extension.
CONTYPE_IMAGE = 4
CONTYPE_TEXT = 5
CONTYPE_HTML = 6


def parse_dsb_date(value: str | None) -> datetime | None:
    """Parse DSB's "02.12.2026 07:40" format into an aware datetime (Berlin)."""
    if not value:
        return None
    for fmt in ("%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y"):
        try:
            return datetime.strptime(value.strip(), fmt).replace(tzinfo=BERLIN)
        except ValueError:
            continue
    return None


def classify(url: str, con_type: int | None = None) -> PageKind:
    path = urlparse(url).path.lower()
    ext = path[path.rfind(".") :] if "." in path.rsplit("/", 1)[-1] else ""
    if ext in _IMAGE_EXT:
        return "image"
    if ext in _HTML_EXT:
        return "html"
    if ext == ".pdf":
        return "pdf"
    if con_type == CONTYPE_IMAGE:
        return "image"
    if con_type == CONTYPE_HTML:
        return "html"
    return "other"


def file_extension(url: str, kind: PageKind) -> str:
    path = urlparse(url).path
    name = path.rsplit("/", 1)[-1]
    if "." in name:
        return name[name.rfind(".") :].lower()
    return {"image": ".jpg", "html": ".html", "pdf": ".pdf"}.get(kind, ".bin")


def slugify(text: str) -> str:
    text = text.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        text = text.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "plan"


class _Serializable:
    def to_dict(self) -> dict[str, Any]:
        def convert(obj: Any) -> Any:
            if isinstance(obj, (datetime, date)):
                return obj.isoformat()
            if isinstance(obj, dict):
                return {k: convert(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [convert(v) for v in obj]
            return obj

        return convert(asdict(self))  # type: ignore[arg-type]


@dataclass
class Page(_Serializable):
    """One file of a plan: an image, an HTML page or a PDF."""

    index: int
    id: str
    title: str
    url: str
    kind: PageKind
    updated: datetime | None


@dataclass
class Plan(_Serializable):
    """A timetable/substitution plan (or document) as listed by DSBmobile."""

    key: str  # stable part of the id (survives plan updates)
    id: str  # full DSB id, changes on every upload
    title: str
    updated: datetime | None
    pages: list[Page] = field(default_factory=list)

    @property
    def kinds(self) -> set[PageKind]:
        return {p.kind for p in self.pages}


@dataclass
class NewsItem(_Serializable):
    id: str
    title: str
    text: str
    date: datetime | None


@dataclass
class UntisDay(_Serializable):
    """One day of an Untis substitution plan, parsed from HTML."""

    title: str  # e.g. "2.12.2026 Mittwoch, Woche A"
    date: date | None
    info: list[list[str]] = field(default_factory=list)  # "Nachrichten zum Tag"
    headers: list[str] = field(default_factory=list)
    rows: list[dict[str, str]] = field(default_factory=list)
    last_updated: str | None = None  # Untis "Stand: ..." line
