"""PyInstaller support: paths, config bootstrap, subprocess command, entrypoint."""

from __future__ import annotations

import os
import shutil
import socket
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import internhunt.__main__ as cli
import internhunt.scrape as scrape_module
from internhunt.app import create_app
from internhunt.config import (
    PACKAGE_DIR,
    assets_dir,
    default_config,
    ensure_config_file,
    is_frozen,
    load_config,
    project_root,
    runtime_dir,
)
from internhunt.db import Database

# Bound at import time, before conftest's autouse fixture stubs it out.
from internhunt.scrape import spawn_scrape_process as real_spawn_scrape_process
from internhunt.sources import DEFAULT_SOURCES

EXAMPLE_CONFIG = project_root() / "config.example.yaml"


@pytest.fixture
def frozen(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    """Pretend to be a onefile build: the .exe, its unpacked files and the CWD
    are three different folders."""
    exe_dir = (tmp_path / "portable").resolve()
    bundle = tmp_path / "_MEI12345"
    elsewhere = tmp_path / "elsewhere"
    for directory in (exe_dir, bundle / "internhunt", elsewhere):
        directory.mkdir(parents=True)
    exe = exe_dir / "internhunt.exe"
    exe.touch()
    for name in ("templates", "static"):
        shutil.copytree(PACKAGE_DIR / name, bundle / "internhunt" / name)

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.chdir(elsewhere)
    return SimpleNamespace(
        exe=exe, dir=exe_dir, assets=bundle / "internhunt", cwd=elsewhere
    )


def test_is_frozen(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert is_frozen() is False
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert is_frozen() is True


# ------------------------------------------------------- bundled, read-only


def test_assets_resolve_to_the_package_when_unfrozen():
    assert assets_dir() == PACKAGE_DIR


def test_assets_resolve_under_meipass_when_frozen(frozen):
    assert assets_dir() == frozen.assets


def test_app_serves_templates_and_static_from_meipass(frozen, tmp_path: Path):
    templates, static = frozen.assets / "templates", frozen.assets / "static"
    (templates / "listings.html").write_text("template from bundle", encoding="utf-8")
    (templates / "sw.js").write_text("// sw from bundle", encoding="utf-8")
    (templates / "manifest.webmanifest").write_text(
        '{"name": "manifest from bundle"}', encoding="utf-8"
    )
    (static / "app.css").write_text("/* css from bundle */", encoding="utf-8")

    cfg = replace(default_config(), db_path=tmp_path / "test.db", seed_demo_data=True)
    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as client:
        assert client.get("/listings").text == "template from bundle"
        assert client.get("/static/app.css").text == "/* css from bundle */"
        assert client.get("/sw.js").text == "// sw from bundle"
        assert client.get("/manifest.webmanifest").json() == {
            "name": "manifest from bundle"
        }


@pytest.mark.parametrize("path", ["/sw.js", "/manifest.webmanifest"])
def test_pwa_files_do_not_depend_on_the_working_directory(
    client, monkeypatch, tmp_path: Path, path: str
):
    monkeypatch.chdir(tmp_path)
    assert client.get(path).status_code == 200


# -------------------------------------------------- writable, beside the exe


def test_default_db_path_is_next_to_the_exe_when_frozen(frozen):
    assert runtime_dir() == frozen.dir
    assert default_config().db_path == frozen.dir / "data" / "internhunt.db"


def test_config_yaml_is_read_from_next_to_the_exe_when_frozen(frozen):
    (frozen.dir / "config.yaml").write_text("port: 9123\n", encoding="utf-8")
    (frozen.cwd / "config.yaml").write_text("port: 7777\n", encoding="utf-8")  # decoy

    cfg = load_config()

    assert cfg.config_path == frozen.dir / "config.yaml"
    assert cfg.port == 9123
    assert cfg.db_path == frozen.dir / "data" / "internhunt.db"


def test_relative_db_paths_resolve_next_to_the_exe_when_frozen(frozen, monkeypatch):
    (frozen.dir / "config.yaml").write_text("db_path: my/jobs.db\n", encoding="utf-8")
    assert load_config().db_path == frozen.dir / "my" / "jobs.db"
    monkeypatch.setenv("INTERNHUNT_DB_PATH", "env/jobs.db")
    assert load_config().db_path == frozen.dir / "env" / "jobs.db"


def test_unfrozen_uses_the_cwd_when_it_has_a_config(monkeypatch, tmp_path: Path):
    (tmp_path / "config.yaml").write_text("port: 9124\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    cfg = load_config()

    assert cfg.port == 9124
    assert cfg.db_path == Path.cwd() / "data" / "internhunt.db"


def test_unfrozen_falls_back_to_the_project_root(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    assert runtime_dir() == project_root()
    assert load_config().config_path == project_root() / "config.yaml"


# ---------------------------------------------------- first-run config.yaml


def test_missing_config_is_created_from_the_bundled_example(frozen):
    shutil.copyfile(EXAMPLE_CONFIG, frozen.assets / "config.example.yaml")

    ensure_config_file()

    created = frozen.dir / "config.yaml"
    assert created.read_bytes() == EXAMPLE_CONFIG.read_bytes()
    assert not (frozen.cwd / "config.yaml").exists()
    assert load_config().config_path == created


def test_existing_config_is_never_overwritten(frozen):
    shutil.copyfile(EXAMPLE_CONFIG, frozen.assets / "config.example.yaml")
    existing = frozen.dir / "config.yaml"
    existing.write_text("port: 9125\n", encoding="utf-8")

    ensure_config_file()

    assert existing.read_text(encoding="utf-8") == "port: 9125\n"


def test_config_is_not_created_when_one_is_given_by_env(frozen, monkeypatch):
    shutil.copyfile(EXAMPLE_CONFIG, frozen.assets / "config.example.yaml")
    monkeypatch.setenv("INTERNHUNT_CONFIG", str(frozen.cwd / "mine.yaml"))

    ensure_config_file()

    assert not (frozen.dir / "config.yaml").exists()


def test_missing_bundled_example_falls_back_to_defaults(frozen, capsys):
    ensure_config_file()  # frozen.assets has no config.example.yaml

    assert "could not create" in capsys.readouterr().out
    assert not (frozen.dir / "config.yaml").exists()
    assert load_config().config_path is None


def test_unwritable_exe_folder_does_not_crash(frozen, monkeypatch, capsys):
    shutil.copyfile(EXAMPLE_CONFIG, frozen.assets / "config.example.yaml")

    def denied(self, *args, **kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "open", denied)
    monkeypatch.setattr(Path, "read_bytes", lambda self: b"port: 8000\n")

    ensure_config_file()

    assert "access denied" in capsys.readouterr().out


def test_unfrozen_never_creates_a_config(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    ensure_config_file()
    assert list(tmp_path.iterdir()) == []


def test_example_config_ships_with_the_default_sources():
    """A shared .exe must not switch on scrapers the project ships disabled."""
    data = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    assert data["sources"] == DEFAULT_SOURCES
    load_config(EXAMPLE_CONFIG)  # and it passes validation


# ------------------------------------------------------- scrape subprocess


@pytest.fixture
def spawned(monkeypatch, tmp_path: Path):
    """Start a scrape through the real spawn code with Popen captured."""
    monkeypatch.delenv("PYINSTALLER_RESET_ENVIRONMENT", raising=False)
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


def test_scrape_subprocess_command_when_unfrozen(spawned):
    call = spawned()
    assert call["command"] == [
        sys.executable, "-m", "internhunt", "scrape",
        "--run-id", call["run_id"], "--triggered-by", "manual",
    ]
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in call["env"]


def test_scrape_subprocess_command_when_frozen(frozen, spawned):
    call = spawned()
    assert call["command"] == [
        str(frozen.exe), "scrape",
        "--run-id", call["run_id"], "--triggered-by", "manual",
    ]
    assert call["cwd"] == str(frozen.dir)
    assert call["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    # Only the child gets it.
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in os.environ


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


def test_no_command_serves_without_a_browser_when_unfrozen(run_cli):
    calls = run_cli()
    [(app, kwargs)] = calls.served
    assert isinstance(app, FastAPI)  # the object, not an import string
    assert kwargs == {"host": "127.0.0.1", "port": 8123}
    assert calls.browser == []


def test_double_click_serves_and_opens_the_browser(frozen, run_cli):
    calls = run_cli()
    [(app, kwargs)] = calls.served
    assert isinstance(app, FastAPI)
    assert calls.browser == [8123]


def test_no_browser_flag(frozen, run_cli):
    calls = run_cli("--no-browser")
    assert len(calls.served) == 1
    assert calls.browser == []


def test_explicit_serve_does_not_open_a_browser(frozen, run_cli):
    calls = run_cli("serve", "--port", "8124")
    [(_, kwargs)] = calls.served
    assert kwargs["port"] == 8124
    assert calls.browser == []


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
def taken_port(monkeypatch, frozen):
    """Something else listens on the port; `answer` is the database it reports."""
    state = SimpleNamespace(answer=None, opened=[], pauses=[])
    monkeypatch.setattr(cli, "_something_answers", lambda host, port: True)
    monkeypatch.setattr(cli, "_running_copy_db", lambda host, port: state.answer)
    monkeypatch.setattr(cli.webbrowser, "open", state.opened.append)
    monkeypatch.setattr("builtins.input", lambda prompt="": state.pauses.append(prompt))
    return state


@pytest.mark.parametrize("answer", ["/other/internhunt.db", None])
def test_second_copy_does_not_start(taken_port, run_cli, frozen, capsys, answer):
    taken_port.answer = answer
    with pytest.raises(SystemExit) as stop:
        run_cli()
    assert stop.value.code == 1
    assert taken_port.opened == []  # that page would show the other copy's data
    assert len(taken_port.pauses) == 1  # a double-clicked window must stay readable
    assert not (frozen.dir / "data").exists()  # no database, so no scrape either
    out = capsys.readouterr().out
    assert (answer or "port kullanımda") in out


def test_same_copy_started_twice_opens_its_page(taken_port, run_cli, frozen):
    taken_port.answer = str(load_config().db_path)
    with pytest.raises(SystemExit) as stop:
        run_cli()
    assert stop.value.code == 0
    assert (len(taken_port.opened), taken_port.pauses) == (1, [])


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


def test_broken_config_is_explained(frozen, run_cli, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    (tmp_path / "cli.yaml").write_text("port: abc\n", encoding="utf-8")
    with pytest.raises(SystemExit) as stop:
        run_cli()
    assert stop.value.code == 2
    assert "port must be a number" in capsys.readouterr().out
