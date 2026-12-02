# dsbmobile-api

> **Unofficial.** This project is not affiliated with, endorsed by or supported by
> heinekingmedia GmbH, the maker of DSBmobile. It uses DSBmobile's undocumented app API,
> which can change or stop working at any time. Use it with your own login, for your own
> plans, and read [Privacy](#privacy) before you run it for anyone else.

Python client, HTTP API, web UI and archive for **DSBmobile** (dsbmobile.de / DSBcontrol).
You give it a DSBmobile login and it pulls the current plans on request: as image/HTML/PDF
files and, for schools that publish Untis HTML, as parsed rows. Run as a Docker container,
it also keeps every plan upload on disk and lets you browse them by date.

## Quick start (Docker)

```bash
docker compose up -d --build
```

Open http://localhost:8000 and enter the DSBmobile login your school gave you. The server
checks it with DSBmobile, saves it to `/data/.env` in the Docker volume and starts archiving
straight away. After that, **Aktuell** shows what is on DSBmobile right now, and **Archiv**
shows a calendar of every archived day. The API docs are at http://localhost:8000/docs.

Set it up right after starting: until a login is saved, anyone who can open the page can
enter one. If you prefer, skip the web setup and put the login in a `.env` file next to
`docker-compose.yml` (see `.env.example`).

It talks to the same API the DSBmobile Android app uses (`mobileapi.dsbcontrol.de`).

## Install

```bash
pip install ".[server]"        # library + CLI + HTTP API
pip install .                  # library + CLI only
```

The package is called `dsbmobile-api`; you import it as `dsbmobile`.
Python 3.10+. Dependencies: `requests`, `beautifulsoup4` (and `fastapi`, `uvicorn` for the server).

## Command line

```bash
export DSB_USERNAME=your-username       # your school's DSBmobile login
dsbmobile list                          # plans and page URLs (asks for the password)
dsbmobile download -o out               # save every page
dsbmobile news
dsbmobile table                         # parsed rows (HTML plans only)
dsbmobile serve --port 8000             # run the HTTP API
```

`-u` / `-p` work instead of `DSB_USERNAME` / `DSB_PASSWORD`; if the password is missing you are
prompted. Prefer the prompt or the variable over `-p`, which ends up in your shell history.
Add `--json` for machine-readable output.

## Library

```python
from dsbmobile import DSBClient, AuthenticationError

dsb = DSBClient("your-username", "your-password")

for plan in dsb.plans():
    print(plan.title, plan.updated, plan.key)
    for page in plan.pages:                 # page.kind: image | html | pdf | other
        content, content_type = dsb.fetch(page)

dsb.download_plans("plans/")                # writes 2026-12-02_0653_<title>_01.jpg ...

for plan in dsb.plans():
    if "html" in plan.kinds:                # Untis HTML plans
        for day in dsb.parse_plan(plan):
            print(day.date, day.info)
            for row in day.rows:            # dicts keyed by the plan's own headers
                print(row)

dsb.news()          # list[NewsItem]
dsb.documents()     # list[Plan]
```

Errors: `AuthenticationError` for a rejected login, `DSBError` for anything else
(unreachable, unexpected response). The client logs in lazily and re-logs in
automatically when the token stops working.

## HTTP API

```bash
uvicorn dsbmobile.server:app --port 8000
curl -u "$DSB_USERNAME:$DSB_PASSWORD" http://localhost:8000/plans
```

Credentials are sent per request as **HTTP Basic auth** (DSBmobile username/password),
so one server can serve several schools. To serve a single fixed account instead, set
`DSB_USERNAME` and `DSB_PASSWORD`; requests without auth then use those.

| Method & path | Returns |
|---|---|
| `GET /plans?q=heute` | All plans (optionally filtered by title), each with pages and a `proxy_url` per page |
| `GET /plans/{key}` | One plan (`key` is the stable GUID; the full `id` also works) |
| `GET /plans/{key}/pages/{n}` | The page file itself (JPEG / HTML / PDF), proxied |
| `GET /plans/{key}/table` | Parsed Untis rows per day (422 if the plan is images) |
| `GET /documents`, `GET /documents/{key}/pages/{n}` | Documents section |
| `GET /news` | News items |
| `GET /setup` | Whether a login is set up, and which file it is saved in |
| `POST /setup` | First-run setup: `{"username", "password"}` as JSON; checks the login with DSBmobile, saves it, starts archiving (409 once set up) |
| `GET /archive/status` | Whether the archive is on, when it last checked, last error |
| `POST /archive/run` | Check DSBmobile now and archive new uploads |
| `GET /archive/dates?month=2026-12` | Days that hold archived plans, with a count each |
| `GET /archive/{date}` | Every upload archived on that day (`date` is `YYYY-MM-DD`) |
| `GET /archive/{date}/{snapshot}` | One archived upload |
| `GET /archive/{date}/{snapshot}/pages/{n}` | An archived page file |
| `GET /archive/{date}/{snapshot}/table` | Parsed Untis rows of an archived HTML plan |
| `GET /` | Web UI |
| `GET /health` | Liveness |
| `GET /docs` | Interactive OpenAPI docs |

Add `?refresh=true` to any endpoint to bypass the cache. Responses are cached per
account for `DSB_CACHE_SECONDS` (default 60).

Example `/plans` item:

```json
{
  "key": "6f0c2b1e-4a7d-4c55-9e21-3b8d7a90c1f4",
  "id": "6f0c2b1e-4a7d-4c55-9e21-3b8d7a90c1f4_639317912021630000",
  "title": "Sektor 1 - DinA4 hoch - schüler-heute",
  "updated": "2026-12-02T06:53:00+01:00",
  "kinds": ["image"],
  "pages": [{
    "index": 0, "title": "schüler-heute", "kind": "image",
    "url": "https://light.dsbcontrol.de/DSBlightWebsite/Data/.../..._000.jpg?...",
    "updated": "2026-12-02T06:53:00+01:00",
    "proxy_url": "/plans/6f0c2b1e-4a7d-4c55-9e21-3b8d7a90c1f4/pages/0"
  }]
}
```

## Archive

With `DSB_ARCHIVE_DIR`, `DSB_USERNAME` and `DSB_PASSWORD` set (the Docker image sets
`DSB_ARCHIVE_DIR=/data`), the server checks that account every `DSB_ARCHIVE_INTERVAL`
seconds and stores each new upload:

```
/data/
  2026-12-02/                                   day DSBmobile says it was uploaded (Berlin time)
    0653_sektor-1-dina4-hoch-schueler-heute_6f0c2b1e/
      meta.json                                 title, upload time, pages, covered dates
      page_01.jpg                               the files exactly as DSBmobile served them
      table.json                                parsed rows (Untis HTML plans only)
  state.json                                    last upload seen per plan
```

- **Filed by upload date.** A plan uploaded on Tuesday for Wednesday sits under Tuesday.
  For Untis HTML plans, `covers` in `meta.json` (and the web UI) lists the days the plan is for.
- **No duplicates.** Schools often re-upload the same plan many times a day. A new upload
  is stored only if its files differ from the previous one of that plan. For Untis HTML
  the rows are compared, so a changed `Stand:` time alone does not count.
- **Plain files.** The archive is a normal folder tree, so you can back it up, rsync it or
  open the images directly.
- **Retention.** `DSB_ARCHIVE_KEEP_DAYS=30` keeps the newest 30 days; `0` (default) keeps everything.

The archive only collects for the one account in `DSB_USERNAME` / `DSB_PASSWORD`. Without
them, an existing archive can still be browsed, but nothing new is added.

## Docker

```bash
docker compose up -d --build        # uses .env and a named volume "archive" for /data
docker compose logs -f              # shows "archived 2026-12-02/0653_..." lines
```

Without compose:

```bash
docker build -t dsbmobile-api .
docker run -d -p 8000:8000 -v dsb-archive:/data \
  --env-file .env dsbmobile-api
```

The container runs as an unprivileged user (uid 10001) and has a healthcheck on `/health`.
If you bind-mount a host folder instead of a named volume, make it writable for that
user first: `mkdir data && sudo chown 10001 data`.

| Variable | Default (image) | Meaning |
|---|---|---|
| `DSB_USERNAME`, `DSB_PASSWORD` | unset | The account to serve without Basic auth, and to archive |
| `DSB_ARCHIVE_DIR` | `/data` | Where the archive lives; unset turns the archive off |
| `DSB_ARCHIVE_INTERVAL` | `300` | Seconds between checks; `0` checks only on `POST /archive/run` |
| `DSB_ARCHIVE_KEEP_DAYS` | `0` | Days to keep; `0` keeps everything |
| `DSB_ENV_FILE` | `/data/.env` | File the web setup saves the login to and reads on start; outside Docker the default is `./.env` |
| `DSB_CACHE_SECONDS` | `60` | Cache time for live API responses |

Basic auth sends the password with every request, so expose the service only over HTTPS
(behind a reverse proxy). With `DSB_USERNAME` / `DSB_PASSWORD` set, anyone who can reach
the server sees that account's plans and archive, so keep it on a private network or
behind your own auth. The web UI and API also work under a sub-path behind a reverse
proxy (start uvicorn with `--root-path /dsb`).

## Web UI

Plain HTML/CSS/JS in `dsbmobile/web/`, served by the same container, with no build step.
It loads no fonts or scripts from other servers.

**First run.** While no login is set up, every page shows a setup form instead. The login is
checked with DSBmobile before anything is saved; a rejected login is reported on the form and
nothing is written. It is saved to `DSB_ENV_FILE` (readable only by the server's user), read
again on every start, and the archive starts at once.

**Where the login comes from.** Environment variables (including a `.env` next to
`docker-compose.yml`) win over the saved file, so the setup form only appears when neither
has a login.

**Changing the login.** Delete the saved file and restart, then set it up again:

```bash
docker compose exec dsbmobile rm /data/.env && docker compose restart
```

## Privacy

Substitution plans contain other people's personal data: teachers' names or initials,
lists of absent teachers, sometimes classes and rooms. The archive keeps all of it, so
over time it becomes a record of who was absent when.

- **For yourself, it's fine.** Running it on your own computer or home network for your own
  plans is private use.
- **Don't make it public.** Don't expose an instance to the internet, publish plan images or
  share the archive. German school authorities advise against putting substitution plans
  online at all, outside a closed group with a login (see, for example,
  [Hessen's guidance](https://kultus.hessen.de/digitalisierung/datenschutz-an-schulen/datenschutz-im-taeglichen-schulbetrieb/vertretungsplaene)).
- **Ask before sharing.** If you want to run it for a class or other group, ask your school
  or its data protection officer first.
- **Delete what you don't need.** `DSB_ARCHIVE_KEEP_DAYS` limits how long plans are kept,
  and removing a day's folder from the archive deletes it.
- **Screenshots and examples.** Real plans show real names. Use made-up data (like
  `tests/fixtures/subst_001.htm`) in screenshots, issues and docs, and never post a login.

## Things worth knowing

- **Images vs. HTML.** Schools choose how they publish. Many upload Untis plans as JPEG
  pages: you get the files, but no rows. Schools that publish Untis
  HTML (`subst_001.htm` …) also get structured rows via `parse_plan()` / `/table`.
- **Plan keys.** A plan's `id` changes with every upload; `key` (the part before `_`)
  stays the same, so use `key` for bookmarks and URLs.
- **Expired tokens.** The API answers a well-formed but unknown token with an empty list,
  not an error. The client treats an empty answer on a token older than 60 s as
  "maybe expired", logs in again and retries once.
- **Untis rows** are dicts keyed by whatever headers the school's plan uses
  (`Klasse(n)`, `Stunde`, `Vertreter`, …). Rows under a grouped class header carry that
  header in `_group`.

## Tests

```bash
pip install ".[test]"
pytest                    # offline, HTTP mocked
DSB_LIVE=1 pytest         # also hits the real API with DSB_USERNAME / DSB_PASSWORD
```

Note: the Untis parser is tested against a sample page in the standard Untis
"Monitor" layout. It has not been run against a live HTML plan yet.
