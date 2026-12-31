"""Starting the app: folders, the scrape subprocess, the browser, a taken port."""

from __future__ import annotations

import os
import socket
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

import internhunt.__main__ as cli
import internhunt.scrape as scrape_module
from internhunt.config import (
    default_config,
    load_config,
    project_root,
    runtime_dir,
)
from internhunt.db import Database

# Bound at import time, before conftest's autouse fixture stubs it out.
from internhunt.scrape import spawn_scrape_process as real_spawn_scrape_process


@pytest.mark.parametrize("path", ["/sw.js", "/manifest.webmanifest"])
def test_pwa_files_do_not_depend_on_the_working_directory(
    client, monkeypatch, tmp_path: Path, path: str
):
    monkeypatch.chdir(tmp_path)
    assert client.get(path).status_code == 200


def test_uses_the_cwd_when_it_has_a_config(monkeypatch, tmp_path: Path):
    (tmp_path / "config.yaml").write_text("port: 9124\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    cfg = load_config()

    assert cfg.port == 9124
    assert cfg.db_path == Path.cwd() / "data" / "internhunt.db"


def test_falls_back_to_the_project_root(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    assert runtime_dir() == project_root()
    assert load_config().config_path == project_root() / "config.yaml"


# ------------------------------------------------------- scrape subprocess


@pytest.fixture
def spawned(monkeypatch, tmp_path: Path):
    """Start a scrape through the real spawn code with Popen captured."""
    monkeypatch.setattr(scrape_module, "spawn_scrape_process", real_spawn_scrape_process)
    captured: dict = {}

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured.update(kwargs)
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(scrape_module.subprocess, "Popen", fake_popen)

    def start() -> dict:
        cfg = replace(
            default_config(), db_path=tmp_path / "test.db", sources={"youthside": True}
        )
        db = Database(cfg.db_path)
        db.init()
        captured["run_id"] = str(scrape_module.start_scrape_via_subprocess(db, cfg))
        return captured

    return start


def test_scrape_subprocess_command(spawned):
    call = spawned()
    assert call["command"] == [
        sys.executable, "-m", "internhunt", "scrape",
        "--run-id", call["run_id"], "--triggered-by", "manual",
    ]
    assert call["cwd"] == str(runtime_dir())


# -------------------------------------------------------------- entrypoint


@pytest.fixture
def run_cli(monkeypatch, tmp_path: Path):
    """Run main() with uvicorn and the browser stubbed out."""
    config_path = tmp_path / "cli.yaml"
    config_path.write_text("port: 8123\n", encoding="utf-8")
    monkeypatch.setenv("INTERNHUNT_CONFIG", str(config_path))
    calls = SimpleNamespace(served=[], browser=[])
    monkeypatch.setattr(
        "uvicorn.run", lambda app, **kwargs: calls.served.append((app, kwargs))
    )
    monkeypatch.setattr(cli, "_open_browser_when_ready", calls.browser.append)

    def run(*args: str) -> SimpleNamespace:
        monkeypatch.setattr(sys, "argv", ["internhunt", *args])
        cli.main()
        return calls

    return run


def test_no_command_serves_without_a_browser(run_cli):
    calls = run_cli()
    [(app, kwargs)] = calls.served
    assert isinstance(app, FastAPI)  # the object, not an import string
    assert kwargs == {"host": "127.0.0.1", "port": 8123}
    assert calls.browser == []


def test_starter_serves_and_opens_the_browser(run_cli):
    calls = run_cli("serve", "--open", "--port", "8124")
    [(app, kwargs)] = calls.served
    assert isinstance(app, FastAPI)
    assert kwargs["port"] == 8124
    assert calls.browser == [8124]


def test_browser_opens_once_the_port_accepts_connections(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        cli._wait_and_open_browser(port, timeout=5.0)
    assert opened == [f"http://127.0.0.1:{port}"]


def test_browser_is_not_opened_if_the_server_never_comes_up(monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(cli.webbrowser, "open", opened.append)

    def refused(*args, **kwargs):
        raise ConnectionRefusedError

    monkeypatch.setattr(cli.socket, "create_connection", refused)
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    cli._wait_and_open_browser(1, timeout=0.05)
    assert opened == []


# ----------------------------------------------------------- port already in use


@pytest.fixture
def taken_port(monkeypatch, tmp_path: Path):
    """Something else listens on the port; `answer` is the database it reports."""
    monkeypatch.setenv("INTERNHUNT_DB_PATH", str(tmp_path / "data" / "own.db"))
    state = SimpleNamespace(answer=None, opened=[])
    monkeypatch.setattr(cli, "_something_answers", lambda host, port: True)
    monkeypatch.setattr(cli, "_running_copy_db", lambda host, port: state.answer)
    monkeypatch.setattr(cli.webbrowser, "open", state.opened.append)
    return state


@pytest.mark.parametrize("answer", ["/other/internhunt.db", None])
def test_second_copy_does_not_start(taken_port, run_cli, tmp_path, capsys, answer):
    taken_port.answer = answer
    with pytest.raises(SystemExit) as stop:
        run_cli("serve", "--open")
    assert stop.value.code == 1
    assert taken_port.opened == []  # that page would show the other copy's data
    assert not (tmp_path / "data").exists()  # no database, so no scrape either
    assert (answer or "port kullanımda") in capsys.readouterr().out


def test_same_copy_started_twice_opens_its_page(taken_port, run_cli):
    taken_port.answer = str(load_config().db_path)
    with pytest.raises(SystemExit) as stop:
        run_cli("serve", "--open")
    assert (stop.value.code, len(taken_port.opened)) == (0, 1)


@pytest.mark.parametrize(("own", "code", "pages"), [(True, 0, 1), (False, 1, 0)])
def test_open_only_opens_this_copy(taken_port, run_cli, own, code, pages):
    taken_port.answer = str(load_config().db_path) if own else "/other/internhunt.db"
    with pytest.raises(SystemExit) as stop:
        run_cli("open")
    assert (stop.value.code, len(taken_port.opened)) == (code, pages)


def test_open_reports_that_nothing_runs(run_cli, monkeypatch):
    monkeypatch.setattr(cli, "_something_answers", lambda host, port: False)
    with pytest.raises(SystemExit) as stop:
        run_cli("open")
    assert stop.value.code == 1


def test_running_copy_reports_its_database(monkeypatch):
    import http.server
    import threading

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"db_path": "/a/internhunt.db"}')

        def log_message(self, *args):
            pass

    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    with http.server.HTTPServer(("127.0.0.1", 0), Health) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        assert cli._running_copy_db("0.0.0.0", server.server_port) == "/a/internhunt.db"


def test_broken_config_is_explained(run_cli, tmp_path, capsys):
    (tmp_path / "cli.yaml").write_text("port: abc\n", encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        run_cli()
    assert stop.value.code == 2
    assert "port must be a number" in capsys.readouterr().out


def test_powershell_scripts_are_ascii():
    """Windows PowerShell reads a file without BOM in the old Windows codepage."""
    for script in (project_root() / "scripts").glob("*.ps1"):
        assert script.read_bytes().isascii(), script.name
