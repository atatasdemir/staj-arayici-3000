"""CLI tests: logs clear subcommand."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

import pytest

from internhunt.__main__ import build_parser, cmd_logs_clear
from internhunt.db import Database


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "cli.db")
    database.init()
    return database


def test_build_parser_has_logs_clear():
    parser = build_parser()
    args = parser.parse_args(["logs", "clear"])
    assert args.command == "logs"
    assert args.logs_command == "clear"
    assert args.keep == 0


def test_build_parser_logs_clear_keep():
    parser = build_parser()
    args = parser.parse_args(["logs", "clear", "--keep", "5"])
    assert args.command == "logs"
    assert args.logs_command == "clear"
    assert args.keep == 5


def test_cmd_logs_clear(db: Database, monkeypatch, tmp_path: Path):
    # Create some runs
    db.insert_scrape_run("manual", "success", "2026-01-01T00:00:00+00:00")
    db.insert_scrape_run("manual", "success", "2026-01-02T00:00:00+00:00")

    # Monkeypatch load_config to use our test db
    from internhunt.config import default_config

    cfg = default_config()
    cfg = replace(cfg, db_path=tmp_path / "cli.db")
    monkeypatch.setattr("internhunt.config.load_config", lambda: cfg)

    args = argparse.Namespace(keep=0)
    result = cmd_logs_clear(args)
    assert result == 0

    # Verify runs were deleted
    remaining = db.list_scrape_runs()
    assert len(remaining) == 0


def test_cmd_logs_clear_keep_latest(db: Database, monkeypatch, tmp_path: Path):
    db.insert_scrape_run("manual", "success", "2026-01-01T00:00:00+00:00")
    db.insert_scrape_run("manual", "success", "2026-01-02T00:00:00+00:00")
    db.insert_scrape_run("manual", "success", "2026-01-03T00:00:00+00:00")

    from internhunt.config import default_config

    cfg = default_config()
    cfg = replace(cfg, db_path=tmp_path / "cli.db")
    monkeypatch.setattr("internhunt.config.load_config", lambda: cfg)

    args = argparse.Namespace(keep=2)
    result = cmd_logs_clear(args)
    assert result == 0

    remaining = db.list_scrape_runs()
    assert len(remaining) == 2
