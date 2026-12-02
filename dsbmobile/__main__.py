"""Command line: python -m dsbmobile {list,download,news,table,serve}"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys

from .client import AuthenticationError, DSBClient, DSBError


def _client(args: argparse.Namespace) -> DSBClient:
    user = args.user or os.environ.get("DSB_USERNAME")
    password = args.password or os.environ.get("DSB_PASSWORD")
    if not user:
        sys.exit("username required: -u/--user or DSB_USERNAME")
    if not password:
        password = getpass.getpass("DSBmobile password: ")
    return DSBClient(user, password)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="dsbmobile", description="Pull plans from DSBmobile")
    p.add_argument("-u", "--user", help="DSBmobile username (or DSB_USERNAME)")
    p.add_argument("-p", "--password", help="DSBmobile password (or DSB_PASSWORD)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list plans and their pages")
    dl = sub.add_parser("download", help="save every plan page to a folder")
    dl.add_argument("-o", "--out", default="plans", help="target folder (default: ./plans)")
    sub.add_parser("news", help="show news items")
    tb = sub.add_parser("table", help="print parsed rows of Untis HTML plans")
    tb.add_argument("key", nargs="?", help="plan key (default: all HTML plans)")
    sv = sub.add_parser("serve", help="run the HTTP API")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    args = p.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        uvicorn.run("dsbmobile.server:app", host=args.host, port=args.port, proxy_headers=True)
        return 0

    dsb = _client(args)
    try:
        if args.cmd == "list":
            plans = dsb.plans()
            if args.json:
                print(json.dumps([pl.to_dict() for pl in plans], indent=2, ensure_ascii=False))
            for pl in [] if args.json else plans:
                when = pl.updated.strftime("%d.%m.%Y %H:%M") if pl.updated else "?"
                print(f"{pl.title}  [{when}]  key={pl.key}")
                for pg in pl.pages:
                    print(f"   {pg.index}: {pg.kind:5} {pg.url}")
        elif args.cmd == "download":
            for path in dsb.download_plans(args.out):
                print(path)
        elif args.cmd == "news":
            items = dsb.news()
            if args.json:
                print(json.dumps([n.to_dict() for n in items], indent=2, ensure_ascii=False))
            for n in [] if args.json else items:
                when = n.date.strftime("%d.%m.%Y %H:%M") if n.date else ""
                print(f"[{when}] {n.title}\n  {n.text}\n")
        elif args.cmd == "table":
            plans = [pl for pl in dsb.plans() if "html" in pl.kinds]
            if args.key:
                plans = [pl for pl in plans if args.key in (pl.key, pl.id)]
            if not plans:
                print("no Untis HTML plans on this account (plans may be images; use 'download')")
            out = []
            for pl in plans:
                days = dsb.parse_plan(pl)
                out.append({"key": pl.key, "title": pl.title, "days": [d.to_dict() for d in days]})
                if not args.json:
                    for d in days:
                        print(f"== {d.title}")
                        for row in d.rows:
                            print("   " + " | ".join(row.values()))
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False))
    except AuthenticationError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except DSBError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
