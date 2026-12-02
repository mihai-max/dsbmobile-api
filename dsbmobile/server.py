"""HTTP API around DSBClient.

Run:  uvicorn dsbmobile.server:app --port 8000
Auth: send the DSBmobile username/password as HTTP Basic auth, or set
      DSB_USERNAME / DSB_PASSWORD to serve one fixed account.
Web:  the web UI is served at /.
Archive: set DSB_ARCHIVE_DIR (and DSB_USERNAME / DSB_PASSWORD) to keep every
      plan upload on disk, browsable by date under /archive.
Setup: DSB_USERNAME / DSB_PASSWORD are also read from DSB_ENV_FILE (default
      ./.env), which the web UI's first-run setup writes via POST /setup.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from fastapi import Depends, FastAPI, HTTPException, Path as PathParam, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .archive import Archive, Archiver
from .client import AuthenticationError, DSBClient, DSBError, find_plan
from .envfile import read_env_file, update_env_file
from .models import Plan

WEB_DIR = Path(__file__).parent / "web"
DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
SNAPSHOT_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"

_basic = HTTPBasic(auto_error=False, realm="DSBmobile")


class _Registry:
    """Keeps one logged-in client per account plus a short response cache."""

    def __init__(self, factory: Callable[[str, str], DSBClient], ttl: float, size: int = 64):
        self.factory = factory
        self.ttl = ttl
        self.size = size
        self._clients: OrderedDict[str, DSBClient] = OrderedDict()
        self._cache: dict[tuple[str, str], tuple[float, Any]] = {}
        self._lock = threading.Lock()

    @staticmethod
    def key(user: str, password: str) -> str:
        return hashlib.sha256(f"{user}\0{password}".encode()).hexdigest()

    def client(self, user: str, password: str) -> tuple[str, DSBClient]:
        k = self.key(user, password)
        with self._lock:
            if k in self._clients:
                self._clients.move_to_end(k)
                return k, self._clients[k]
            c = self.factory(user, password)
            self._clients[k] = c
            while len(self._clients) > self.size:
                old, _ = self._clients.popitem(last=False)
                self._cache = {ck: v for ck, v in self._cache.items() if ck[0] != old}
            return k, c

    def forget(self, k: str) -> None:
        with self._lock:
            self._clients.pop(k, None)
            self._cache = {ck: v for ck, v in self._cache.items() if ck[0] != k}

    def cached(self, k: str, name: str, fn: Callable[[], Any], refresh: bool) -> Any:
        now = time.monotonic()
        with self._lock:
            hit = self._cache.get((k, name))
        if hit and not refresh and hit[0] > now:
            return hit[1]
        value = fn()
        with self._lock:
            self._cache[(k, name)] = (now + self.ttl, value)
        return value


class _Account:
    def __init__(self, registry: _Registry, key: str, client: DSBClient):
        self.registry, self.key, self.client = registry, key, client

    def get(self, name: str, fn: Callable[[], Any], refresh: bool = False) -> Any:
        try:
            return self.registry.cached(self.key, name, fn, refresh)
        except AuthenticationError:
            self.registry.forget(self.key)
            raise


class SetupRequest(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=500)


def _account_configured() -> bool:
    return bool(os.environ.get("DSB_USERNAME") and os.environ.get("DSB_PASSWORD"))


def load_env_file(path: str | Path) -> list[str]:
    """Copy DSB_* settings from a .env file into the environment. Variables
    that are already set win. Returns the keys that were taken from the file."""
    taken = []
    for key, value in read_env_file(path).items():
        if key.startswith("DSB_") and key != "DSB_ENV_FILE" and value and not os.environ.get(key):
            os.environ[key] = value
            taken.append(key)
    return taken


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def create_app(
    client_factory: Callable[[str, str], DSBClient] = DSBClient,
    cache_seconds: float | None = None,
    archive_dir: str | Path | None = None,
    archive_interval: float | None = None,
    archive_keep_days: int | None = None,
    env_file: str | Path | None = None,
) -> FastAPI:
    env_path = Path(env_file if env_file is not None else os.environ.get("DSB_ENV_FILE") or ".env")
    load_env_file(env_path)

    ttl = cache_seconds if cache_seconds is not None else _env_float("DSB_CACHE_SECONDS", 60)
    registry = _Registry(client_factory, ttl)

    archive_dir = archive_dir if archive_dir is not None else os.environ.get("DSB_ARCHIVE_DIR") or None
    interval = archive_interval if archive_interval is not None else _env_float("DSB_ARCHIVE_INTERVAL", 300)
    keep_days = (
        archive_keep_days if archive_keep_days is not None
        else int(_env_float("DSB_ARCHIVE_KEEP_DAYS", 0))
    )
    archive = Archive(archive_dir) if archive_dir else None
    archiver: Archiver | None = None

    def get_archiver() -> Archiver | None:
        """The archiver for the fixed account, created once credentials are known."""
        nonlocal archiver
        user, pw = os.environ.get("DSB_USERNAME"), os.environ.get("DSB_PASSWORD")
        if archive is not None and archiver is None and user and pw:
            archiver = Archiver(client_factory(user, pw), archive, interval, keep_days)
        return archiver

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Show archive activity in the container log next to uvicorn's lines.
        logging.basicConfig(level=logging.WARNING, format="%(levelname)s:     %(name)s: %(message)s")
        logging.getLogger("dsbmobile").setLevel(logging.INFO)
        arc = get_archiver()
        if arc is not None:
            arc.start()
        elif archive is not None:
            logging.getLogger("dsbmobile.archive").warning(
                "no DSBmobile account yet: open the web UI to set one up (it is saved "
                "to %s), or set DSB_USERNAME / DSB_PASSWORD", env_path
            )
        yield
        if arc is not None:
            arc.stop()

    app = FastAPI(
        title="dsbmobile-api",
        version=__version__,
        description="Unofficial API for DSBmobile substitution plans, not affiliated with "
        "heinekingmedia. Authenticate with your DSBmobile username and password as HTTP "
        "Basic auth.",
        lifespan=lifespan,
    )

    def account(creds: HTTPBasicCredentials | None = Depends(_basic)) -> _Account:
        if creds and creds.username:
            user, pw = creds.username, creds.password
        else:
            user, pw = os.environ.get("DSB_USERNAME"), os.environ.get("DSB_PASSWORD")
        if not user or not pw:
            raise HTTPException(
                401,
                "DSBmobile username and password required (HTTP Basic auth)",
                headers={"WWW-Authenticate": 'Basic realm="DSBmobile"'},
            )
        k, client = registry.client(user, pw)
        return _Account(registry, k, client)

    @app.exception_handler(AuthenticationError)
    def _auth_error(_: Request, exc: AuthenticationError) -> JSONResponse:
        return JSONResponse(
            {"detail": str(exc)}, 401, headers={"WWW-Authenticate": 'Basic realm="DSBmobile"'}
        )

    @app.exception_handler(DSBError)
    def _dsb_error(_: Request, exc: DSBError) -> JSONResponse:
        return JSONResponse({"detail": f"DSBmobile error: {exc}"}, 502)

    def plan_json(request: Request, section: str, plan: Plan) -> dict[str, Any]:
        root = request.scope.get("root_path", "")
        data = plan.to_dict()
        data["kinds"] = sorted(plan.kinds)
        for page in data["pages"]:
            page["proxy_url"] = f"{root}/{section}/{plan.key}/pages/{page['index']}"
        if section == "plans" and "html" in plan.kinds:
            data["table_url"] = f"{root}/plans/{plan.key}/table"
        return data

    def lookup(acc: _Account, section: str, key: str, refresh: bool) -> Plan:
        fetch = acc.client.plans if section == "plans" else acc.client.documents
        plan = find_plan(acc.get(section, fetch, refresh), key)
        if plan is None and not refresh:  # maybe a new upload replaced it
            plan = find_plan(acc.get(section, fetch, True), key)
        if plan is None:
            raise HTTPException(404, f"no {section[:-1]} with key {key!r}")
        return plan

    def page_response(acc: _Account, plan: Plan, index: int) -> Response:
        if not 0 <= index < len(plan.pages):
            raise HTTPException(404, f"page {index} not found; plan has {len(plan.pages)}")
        content, ctype = acc.client.fetch(plan.pages[index])
        return Response(content, media_type=ctype, headers={"Cache-Control": f"max-age={int(ttl)}"})

    @app.get("/health", tags=["meta"])
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/plans", tags=["plans"], summary="List all plans with their pages")
    def list_plans(
        request: Request,
        q: str | None = Query(None, description="Only plans whose title contains this text"),
        refresh: bool = Query(False, description="Bypass the cache"),
        acc: _Account = Depends(account),
    ) -> list[dict[str, Any]]:
        plans = acc.get("plans", acc.client.plans, refresh)
        if q:
            plans = [p for p in plans if q.lower() in p.title.lower()]
        return [plan_json(request, "plans", p) for p in plans]

    @app.get("/plans/{key}", tags=["plans"], summary="One plan by key or id")
    def get_plan(request: Request, key: str, refresh: bool = False, acc: _Account = Depends(account)) -> dict[str, Any]:
        return plan_json(request, "plans", lookup(acc, "plans", key, refresh))

    @app.get(
        "/plans/{key}/pages/{index}",
        tags=["plans"],
        summary="Download one page (image, HTML or PDF)",
        response_class=Response,
    )
    def get_plan_page(key: str, index: int, refresh: bool = False, acc: _Account = Depends(account)) -> Response:
        return page_response(acc, lookup(acc, "plans", key, refresh), index)

    @app.get("/plans/{key}/table", tags=["plans"], summary="Parsed rows of an Untis HTML plan")
    def get_plan_table(key: str, refresh: bool = False, acc: _Account = Depends(account)) -> dict[str, Any]:
        plan = lookup(acc, "plans", key, refresh)
        if "html" not in plan.kinds:
            raise HTTPException(
                422,
                f"plan {key!r} is published as {', '.join(sorted(plan.kinds)) or 'nothing'}, "
                "not Untis HTML, so there is no table to parse; download its pages instead",
            )
        days = acc.get(f"table:{plan.id}", lambda: acc.client.parse_plan(plan), refresh)
        return {"key": plan.key, "title": plan.title, "days": [d.to_dict() for d in days]}

    @app.get("/documents", tags=["documents"])
    def list_documents(request: Request, refresh: bool = False, acc: _Account = Depends(account)) -> list[dict[str, Any]]:
        return [plan_json(request, "documents", p) for p in acc.get("documents", acc.client.documents, refresh)]

    @app.get("/documents/{key}/pages/{index}", tags=["documents"], response_class=Response)
    def get_document_page(key: str, index: int, refresh: bool = False, acc: _Account = Depends(account)) -> Response:
        return page_response(acc, lookup(acc, "documents", key, refresh), index)

    @app.get("/news", tags=["news"])
    def list_news(refresh: bool = False, acc: _Account = Depends(account)) -> list[dict[str, Any]]:
        return [n.to_dict() for n in acc.get("news", acc.client.news, refresh)]

    # --------------------------------------------------------------- archive
    def need_archive() -> Archive:
        if archive is None:
            raise HTTPException(
                404, "the archive is off; set DSB_ARCHIVE_DIR (plus DSB_USERNAME / DSB_PASSWORD) to turn it on"
            )
        return archive

    def snapshot_json(request: Request, meta: dict[str, Any]) -> dict[str, Any]:
        root = request.scope.get("root_path", "")
        base = f"{root}/archive/{meta['date']}/{meta['snapshot']}"
        data = {k: v for k, v in meta.items() if k != "fingerprint"}
        data["url"] = base
        data["pages"] = [
            {**{k: v for k, v in page.items() if k != "sha256"}, "archive_url": f"{base}/pages/{page['index']}"}
            for page in meta.get("pages", [])
        ]
        if meta.get("covers") or "html" in meta.get("kinds", []):
            data["table_url"] = f"{base}/table"
        return data

    @app.get("/archive/status", tags=["archive"], summary="Is the archive on, and when did it last check")
    def archive_status() -> dict[str, Any]:
        arc = get_archiver()
        return {
            "enabled": archive is not None,
            "collecting": arc is not None,
            "account_configured": bool(os.environ.get("DSB_USERNAME") and os.environ.get("DSB_PASSWORD")),
            "interval_seconds": interval if arc else None,
            "keep_days": keep_days or None,
            "last_run": arc.last_run.isoformat(timespec="seconds") if arc and arc.last_run else None,
            "last_error": arc.last_error if arc else None,
            "snapshots": archive.count() if archive else 0,
        }

    @app.post("/archive/run", tags=["archive"], summary="Check DSBmobile now and archive new uploads")
    def archive_run(request: Request) -> dict[str, Any]:
        need_archive()
        arc = get_archiver()
        if arc is None:
            raise HTTPException(409, "set DSB_USERNAME and DSB_PASSWORD so the archive knows which account to check")
        stored = arc.run_once()
        return {"added": [snapshot_json(request, m) for m in stored]}

    @app.get("/archive/dates", tags=["archive"], summary="Days that have archived plans")
    def archive_dates(
        month: str | None = Query(None, pattern=r"^\d{4}-\d{2}$", description="Only this month, YYYY-MM"),
    ) -> list[dict[str, Any]]:
        return need_archive().dates(month)

    @app.get("/archive/{day}", tags=["archive"], summary="Every plan upload archived on a day")
    def archive_day(request: Request, day: str = PathParam(..., pattern=DATE_PATTERN)) -> dict[str, Any]:
        snaps = need_archive().snapshots(day)
        return {"date": day, "snapshots": [snapshot_json(request, m) for m in snaps]}

    def need_snapshot(day: str, name: str) -> dict[str, Any]:
        meta = need_archive().snapshot(day, name)
        if meta is None:
            raise HTTPException(404, f"nothing archived as {day}/{name}")
        return meta

    @app.get("/archive/{day}/{name}", tags=["archive"], summary="One archived upload")
    def archive_snapshot(
        request: Request,
        day: str = PathParam(..., pattern=DATE_PATTERN),
        name: str = PathParam(..., pattern=SNAPSHOT_PATTERN),
    ) -> dict[str, Any]:
        return snapshot_json(request, need_snapshot(day, name))

    @app.get("/archive/{day}/{name}/pages/{index}", tags=["archive"], response_class=Response,
             summary="One archived page file")
    def archive_page(
        index: int,
        day: str = PathParam(..., pattern=DATE_PATTERN),
        name: str = PathParam(..., pattern=SNAPSHOT_PATTERN),
    ) -> Response:
        need_snapshot(day, name)
        found = need_archive().page_file(day, name, index)
        if found is None:
            raise HTTPException(404, f"page {index} not found in {day}/{name}")
        path, ctype = found
        # Archived files never change, so browsers may keep them.
        return FileResponse(path, media_type=ctype, headers={"Cache-Control": "max-age=31536000, immutable"})

    @app.get("/archive/{day}/{name}/table", tags=["archive"], summary="Parsed rows of an archived Untis plan")
    def archive_table(
        day: str = PathParam(..., pattern=DATE_PATTERN),
        name: str = PathParam(..., pattern=SNAPSHOT_PATTERN),
    ) -> dict[str, Any]:
        meta = need_snapshot(day, name)
        days = need_archive().table(day, name)
        if days is None:
            raise HTTPException(422, f"{day}/{name} was published as {', '.join(meta.get('kinds', []))}, not Untis HTML")
        return {"key": meta["key"], "title": meta["title"], "days": days}

    # ----------------------------------------------------------------- setup
    setup_lock = threading.Lock()

    @app.get("/setup", tags=["setup"], summary="Is a DSBmobile account set up for this server")
    def setup_status() -> dict[str, Any]:
        return {
            "configured": _account_configured(),
            "env_file": str(env_path.absolute()),
            "archive": archive is not None,
            "interval_seconds": interval if archive is not None else None,
        }

    def require_json(request: Request) -> None:
        # A JSON body cannot be sent cross-site without a CORS preflight, so
        # another website cannot submit this form in the visitor's name.
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise HTTPException(415, "send the login as application/json")

    @app.post("/setup", tags=["setup"], status_code=201, dependencies=[Depends(require_json)],
              summary="First-run setup: check a DSBmobile login and save it to the .env file")
    def setup(body: SetupRequest) -> dict[str, Any]:
        with setup_lock:
            if _account_configured():
                raise HTTPException(409, "an account is already set up; change it in the .env file")
            user, pw = body.username.strip(), body.password
            try:
                client_factory(user, pw).login()
            except AuthenticationError:
                # Not 401: that would make the browser show its own login box.
                raise HTTPException(400, "DSBmobile rejected the username or password") from None
            try:
                update_env_file(env_path, {"DSB_USERNAME": user, "DSB_PASSWORD": pw})
            except (OSError, ValueError) as e:
                raise HTTPException(500, f"could not write {env_path}: {getattr(e, 'strerror', None) or e}") from None
            os.environ["DSB_USERNAME"] = user
            os.environ["DSB_PASSWORD"] = pw
            arc = get_archiver()
            if arc is not None:
                arc.start()
        return {"configured": True, "env_file": str(env_path.absolute()), "archiving": arc is not None}

    # ---------------------------------------------------------------- web UI
    if WEB_DIR.is_dir():
        app.mount("/ui", StaticFiles(directory=WEB_DIR), name="ui")

        @app.get("/", include_in_schema=False)
        def index() -> Response:
            return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})
    else:  # pragma: no cover
        @app.get("/", include_in_schema=False)
        def index_missing() -> Response:
            return RedirectResponse("docs")

    return app


app = create_app()
