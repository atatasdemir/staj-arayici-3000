"""Command line entry point: `python -m internhunt [serve]`.

Milestone 2 adds the `scrape` subcommand (the single entry point for all
scraping; the web UI launches it as a separate subprocess).
"""

from __future__ import annotations

import argparse
import sys


def main() -> None:
    # Windows consoles often use legacy codepages (cp1252); never let a stray
    # non-ASCII character crash the server on startup.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):  # pragma: no cover
            pass

    parser = argparse.ArgumentParser(
        prog="internhunt",
        description="InternHunt - personal internship finder",
    )
    subparsers = parser.add_subparsers(dest="command")

    serve = subparsers.add_parser(
        "serve", help="run the web UI + JSON API (default)"
    )
    serve.add_argument("--host", default=None, help="override config host")
    serve.add_argument("--port", type=int, default=None, help="override config port")

    args = parser.parse_args()
    if args.command not in (None, "serve"):
        parser.error(f"unknown command: {args.command}")

    from internhunt.app import create_app
    from internhunt.config import load_config

    cfg = load_config()
    host = args.host or cfg.host
    port = args.port or cfg.port

    import uvicorn

    print(f"InternHunt -> http://{host}:{port}  (API docs: http://{host}:{port}/docs)")
    uvicorn.run(create_app(cfg), host=host, port=port)


if __name__ == "__main__":
    main()
