"""Command line entry point: `python -m internhunt [serve|scrape|seed-demo]`.

- `serve`   run the web UI + JSON API (default when no command is given; the
             frozen .exe also opens a browser in that case, unless --no-browser).
- `scrape`  THE single scraping entry point; the web "Scrape now" button
             launches this command as a separate subprocess and watches SQLite.
- `seed-demo`  manually insert the milestone-1 demo data (development only;
             fresh databases stay clean by default - config seed_demo_data).
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import webbrowser
from dataclasses import replace


def _reconfigure_streams() -> None:
    # Windows consoles often use legacy codepages (cp1252); never let a stray
    # non-ASCII character crash the server on startup.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover
            pass


def _wait_and_open_browser(port: int, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        except OSError:
            time.sleep(0.2)
        else:
            webbrowser.open(f"http://127.0.0.1:{port}")
            return


def _open_browser_when_ready(port: int) -> None:
    # uvicorn.run() blocks and only binds the port once it is inside, so wait
    # for the port in the background.
    threading.Thread(target=_wait_and_open_browser, args=(port,), daemon=True).start()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="internhunt",
        description="InternHunt - personal internship finder",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="do not open a browser when the .exe is started without a command",
    )
    # No command means `serve`, which reads these.
    parser.set_defaults(host=None, port=None)
    subparsers = parser.add_subparsers(dest="command")

    serve = subparsers.add_parser(
        "serve", help="run the web UI + JSON API (default)"
    )
    serve.add_argument("--host", default=None, help="override config host")
    serve.add_argument("--port", type=int, default=None, help="override config port")

    scrape = subparsers.add_parser(
        "scrape", help="run enabled source adapters (the single scrape entry point)"
    )
    scrape.add_argument(
        "--source",
        action="append",
        dest="sources",
        metavar="ID",
        help="only this source (repeatable); runs even if disabled in config",
    )
    scrape.add_argument(
        "--triggered-by",
        choices=("manual", "scheduled", "startup"),
        default="manual",
        help="who started this run (recorded in scrape_runs)",
    )
    scrape.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="reuse a run row the web server already created",
    )

    subparsers.add_parser(
        "seed-demo", help="insert demo data into an empty database (development)"
    )

    logs = subparsers.add_parser(
        "logs", help="manage scrape logs (view, clear)"
    )
    logs_sub = logs.add_subparsers(dest="logs_command")
    logs_clear = logs_sub.add_parser(
        "clear", help="delete scrape run history and logs"
    )
    logs_clear.add_argument(
        "--keep",
        type=int,
        default=0,
        metavar="N",
        help="keep the latest N completed runs (default: 0 = clear all)",
    )
    return parser


def cmd_logs_clear(args: argparse.Namespace) -> int:
    from internhunt.config import load_config
    from internhunt.db import Database
    from internhunt.scrape import fail_stale_runs

    cfg = load_config()
    db = Database(cfg.db_path)
    db.init()
    fail_stale_runs(db)
    keep = args.keep
    deleted = db.delete_scrape_runs(keep_latest=keep)
    if keep > 0:
        print(f"Deleted {deleted} scrape run(s); kept the latest {keep}.")
    else:
        print(f"Deleted {deleted} scrape run(s).")
    return 0


def cmd_scrape(args: argparse.Namespace) -> int:
    from internhunt.config import load_config
    from internhunt.scrape import ScrapeConflict, run_scrape

    cfg = load_config()
    try:
        run = run_scrape(
            cfg,
            sources=args.sources,
            triggered_by=args.triggered_by,
            run_id=args.run_id,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ScrapeConflict as exc:
        print(f"nothing to do: run #{exc.run_id} is still going")
        return 0

    for source in run["sources"]:
        line = f"  {source['source']}: {source['status']}"
        if source["listings_found"]:
            line += f" ({source['listings_found']} listings)"
        if source["error"]:
            line += f" - {source['error']}"
        print(line)
    print(f"run #{run['id']}: {run['status']}")
    # Exit codes for schedulers: 0 = ok, 1 = partial, 2 = failed/bad usage.
    return {"success": 0, "partial": 1}.get(run["status"], 2)


def cmd_seed_demo() -> int:
    from internhunt.config import load_config
    from internhunt.db import Database
    from internhunt.fake import seed_demo

    cfg = load_config()
    db = Database(cfg.db_path)
    db.init()
    count = db.count_listings()
    if count:
        print(f"error: {cfg.db_path} already contains {count} listings; not seeding")
        return 1
    seed_demo(db)
    print(f"demo data seeded into {cfg.db_path}")
    return 0


def main() -> None:
    _reconfigure_streams()
    parser = build_parser()
    args = parser.parse_args()

    from internhunt.config import ensure_config_file, is_frozen, load_config

    ensure_config_file()

    if args.command == "scrape":
        sys.exit(cmd_scrape(args))
    if args.command == "seed-demo":
        sys.exit(cmd_seed_demo())
    if args.command == "logs":
        if args.logs_command == "clear":
            sys.exit(cmd_logs_clear(args))
        parser.error(f"unknown logs command: {args.logs_command}")
    if args.command not in (None, "serve"):
        parser.error(f"unknown command: {args.command}")

    from internhunt.app import create_app

    cfg = load_config()
    host = args.host or cfg.host
    port = args.port or cfg.port
    # --host/--port are the top precedence layer, so the app has to be built from
    # them: its safety check must judge the address that will really be bound.
    # Building it first also means a refused start prints nothing but the reason.
    app = create_app(replace(cfg, host=host, port=port))

    import uvicorn

    auth = "password required" if cfg.auth_password else "no password"
    print(f"InternHunt -> http://{host}:{port}  ({auth}; API docs: http://{host}:{port}/docs)")
    if is_frozen() and args.command is None and not args.no_browser:
        _open_browser_when_ready(port)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
