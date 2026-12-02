"""Archive of plan versions on disk, filed by upload date.

Layout below the data directory:

    2026-12-02/
        0653_schueler-heute_02a30191/
            meta.json          what was archived, and when
            page_01.jpg ...    the plan's files, unchanged
            table.json         parsed rows (Untis HTML plans only)
    state.json                 last seen upload per plan, for de-duplication

A plan is filed under the day DSBmobile says it was uploaded (Berlin time).
A new upload is only stored when its content differs from the previous one
of the same plan, so a school that re-uploads an unchanged plan every few
minutes does not fill the disk.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .client import DSBClient, DSBError
from .models import BERLIN, Plan, file_extension, slugify
from .untis import merge_days, parse_untis_html

log = logging.getLogger("dsbmobile.archive")

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SNAPSHOT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
SECTIONS = ("plans", "documents")


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Archive:
    """Reads and writes the archive directory. Safe to use from several threads."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self._lock = threading.Lock()
        self._state: dict[str, dict[str, str]] | None = None

    # ----------------------------------------------------------------- state
    def _load_state(self) -> dict[str, dict[str, str]]:
        if self._state is None:
            data = _read_json(self.root / "state.json")
            self._state = data if isinstance(data, dict) else {}
        return self._state

    def is_known(self, section: str, plan: Plan) -> bool:
        """True if this exact upload was already looked at."""
        with self._lock:
            return self._load_state().get(f"{section}/{plan.key}", {}).get("id") == plan.id

    # ----------------------------------------------------------------- write
    def store(
        self,
        section: str,
        plan: Plan,
        files: list[tuple[bytes, str]],
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Store one upload of a plan. `files` holds (content, content_type)
        per page, in page order. Returns the snapshot's metadata, or None if
        the content matches the previous upload of this plan."""
        now = now or datetime.now(BERLIN)
        when = (plan.updated or now).astimezone(BERLIN)

        days = merge_days(
            [d for page, (content, _) in zip(plan.pages, files) if page.kind == "html"
             for d in parse_untis_html(content)]
        )
        table = [d.to_dict() for d in days]

        digest = hashlib.sha256()
        for page, (content, _) in zip(plan.pages, files):
            if page.kind == "html" and table:
                continue  # compared through the parsed rows below
            digest.update(hashlib.sha256(content).digest())
        # Untis stamps every export with "Stand: <time>", so compare the rows.
        comparable = [{k: v for k, v in d.items() if k != "last_updated"} for d in table]
        digest.update(json.dumps(comparable, sort_keys=True).encode())
        fingerprint = digest.hexdigest()

        state_key = f"{section}/{plan.key}"
        with self._lock:
            state = self._load_state()
            if state.get(state_key, {}).get("fingerprint") == fingerprint:
                state[state_key]["id"] = plan.id
                self._save_state()
                return None

            day = when.date().isoformat()
            day_dir = self.root / day
            day_dir.mkdir(parents=True, exist_ok=True)
            base = f"{when:%H%M}_{slugify(plan.title)[:60]}_{slugify(plan.key)[:8]}"
            name, n = base, 1
            while (day_dir / name).exists():
                n += 1
                name = f"{base}-{n}"

            tmp = day_dir / f".tmp-{name}"
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir()
            pages = []
            for page, (content, ctype) in zip(plan.pages, files):
                filename = f"page_{page.index + 1:02d}{file_extension(page.url, page.kind)}"
                (tmp / filename).write_bytes(content)
                pages.append({
                    "index": page.index,
                    "title": page.title,
                    "kind": page.kind,
                    "file": filename,
                    "content_type": ctype.split(";")[0].strip() or "application/octet-stream",
                    "size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                    "source_url": page.url,
                })
            if table:
                _write_json(tmp / "table.json", table)
            meta = {
                "snapshot": name,
                "date": day,
                "section": section,
                "key": plan.key,
                "id": plan.id,
                "title": plan.title,
                "updated": plan.updated.isoformat() if plan.updated else None,
                "archived_at": now.isoformat(timespec="seconds"),
                "kinds": sorted(plan.kinds),
                "covers": [d["date"] for d in table if d["date"]],
                "fingerprint": fingerprint,
                "pages": pages,
            }
            _write_json(tmp / "meta.json", meta)
            os.replace(tmp, day_dir / name)

            state[state_key] = {"id": plan.id, "fingerprint": fingerprint}
            self._save_state()
        return meta

    def _save_state(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        _write_json(self.root / "state.json", self._state)

    def prune(self, keep_days: int, today: date | None = None) -> list[str]:
        """Keep the newest keep_days calendar days (today counts as one) and
        delete older ones. Returns the deleted dates."""
        if keep_days <= 0:
            return []
        cutoff = ((today or datetime.now(BERLIN).date()) - timedelta(days=keep_days - 1)).isoformat()
        removed = [d for d in self._day_names() if d < cutoff]
        for d in removed:
            shutil.rmtree(self.root / d, ignore_errors=True)
        return removed

    # ------------------------------------------------------------------ read
    def _day_names(self) -> list[str]:
        try:
            return sorted(p.name for p in self.root.iterdir() if p.is_dir() and DATE_RE.match(p.name))
        except OSError:
            return []

    def _snapshot_dirs(self, day: str) -> list[Path]:
        try:
            return sorted(
                p for p in (self.root / day).iterdir()
                if SNAPSHOT_RE.match(p.name) and (p / "meta.json").is_file()
            )
        except OSError:
            return []

    def dates(self, month: str | None = None) -> list[dict[str, Any]]:
        """Days that hold at least one snapshot; `month` is "YYYY-MM"."""
        out = []
        for day in self._day_names():
            if month and not day.startswith(month + "-"):
                continue
            count = len(self._snapshot_dirs(day))
            if count:
                out.append({"date": day, "snapshots": count})
        return out

    def snapshots(self, day: str) -> list[dict[str, Any]]:
        """All snapshots filed under a day, oldest upload first."""
        if not DATE_RE.match(day):
            return []
        metas = [m for m in (_read_json(p / "meta.json") for p in self._snapshot_dirs(day))
                 if isinstance(m, dict)]
        return sorted(metas, key=lambda m: (m.get("updated") or m.get("archived_at") or "", m.get("title", "")))

    def snapshot(self, day: str, name: str) -> dict[str, Any] | None:
        if not DATE_RE.match(day) or not SNAPSHOT_RE.match(name):
            return None
        meta = _read_json(self.root / day / name / "meta.json")
        return meta if isinstance(meta, dict) else None

    def page_file(self, day: str, name: str, index: int) -> tuple[Path, str] | None:
        """Path and content type of one archived page."""
        meta = self.snapshot(day, name)
        for page in (meta or {}).get("pages", []):
            if page.get("index") == index:
                path = self.root / day / name / Path(str(page.get("file", ""))).name
                if path.is_file():
                    return path, page.get("content_type", "application/octet-stream")
        return None

    def table(self, day: str, name: str) -> list[dict[str, Any]] | None:
        if self.snapshot(day, name) is None:
            return None
        data = _read_json(self.root / day / name / "table.json")
        return data if isinstance(data, list) else None

    def count(self) -> int:
        return sum(len(self._snapshot_dirs(d)) for d in self._day_names())


class Archiver:
    """Checks one DSBmobile account on a timer and archives new uploads."""

    def __init__(
        self,
        client: DSBClient,
        archive: Archive,
        interval: float = 300.0,
        keep_days: int = 0,
    ) -> None:
        self.client = client
        self.archive = archive
        self.interval = interval
        self.keep_days = keep_days
        self.last_run: datetime | None = None
        self.last_error: str | None = None
        self._run_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> list[dict[str, Any]]:
        """Check the account now. Returns the snapshots that were added."""
        with self._run_lock:
            stored = []
            try:
                for section in SECTIONS:
                    plans = self.client.plans() if section == "plans" else self.client.documents()
                    for plan in plans:
                        if not plan.pages or self.archive.is_known(section, plan):
                            continue
                        files = [self.client.fetch(page) for page in plan.pages]
                        meta = self.archive.store(section, plan, files)
                        if meta:
                            stored.append(meta)
                            log.info("archived %s/%s (%s)", meta["date"], meta["snapshot"], plan.title)
                self.archive.prune(self.keep_days)
                self.last_error = None
            except (DSBError, OSError) as e:
                self.last_error = str(e)
                log.warning("archive run failed: %s", e)
                raise
            finally:
                self.last_run = datetime.now(BERLIN)
            return stored

    def start(self) -> None:
        if self._thread is None and self.interval > 0:
            self._thread = threading.Thread(target=self._loop, name="dsb-archiver", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while True:
            try:
                self.run_once()
            except (DSBError, OSError):
                pass  # recorded in last_error; try again next round
            except Exception:  # keep the timer alive whatever happens
                log.exception("archive run crashed")
            if self._stop.wait(self.interval):
                return
