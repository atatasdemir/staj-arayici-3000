"""Startup catch-up and stale-run reaping, exercised through the real app.

The subprocess spawn is always faked; PID liveness is faked too, except in the
one test that checks the real OS probe.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from internhunt import scrape as scrape_module
from internhunt.app import create_app
from internhunt.config import default_config
from internhunt.db import Database, utcnow
from internhunt.scrape import fail_stale_runs, run_scrape

LIVE_PID = 1001
DEAD_PID = 1002


def ago(**kwargs) -> str:
    return (datetime.now(timezone.utc) - timedelta(**kwargs)).isoformat(
        timespec="seconds"
    )


@pytest.fixture
def cfg(tmp_path):
    return replace(
        default_config(),
        db_path=tmp_path / "catchup.db",
        seed_demo_data=False,
        config_path=None,
        catch_up_hours=20,
        sources={"youthall": True},
    )


@pytest.fixture
def db(cfg) -> Database:
    database = Database(cfg.db_path)
    database.init()
    return database


@pytest.fixture
def spawned(monkeypatch) -> list[tuple[int, str]]:
    calls: list[tuple[int, str]] = []

    def fake_spawn(run_id: int, triggered_by: str = "manual") -> int:
        calls.append((run_id, triggered_by))
        return LIVE_PID

    monkeypatch.setattr(scrape_module, "spawn_scrape_process", fake_spawn)
    return calls


@pytest.fixture(autouse=True)
def fake_liveness(monkeypatch):
    monkeypatch.setattr(scrape_module, "_pid_alive", lambda pid: pid == LIVE_PID)


def add_success(db: Database, finished_at: str) -> int:
    return add_finished(db, "success", finished_at)


def add_finished(db: Database, status: str, finished_at: str, sources=("youthall",)) -> int:
    run_id = db.insert_scrape_run("manual", status, finished_at, finished_at)
    for source in sources:
        db.insert_scrape_source(run_id, source, "success")
    return run_id


def add_running(db: Database, pid: int | None, started_at: str | None = None) -> int:
    run_id = db.insert_scrape_run("manual", "running", started_at or utcnow())
    if pid is not None:
        db.insert_scrape_log(run_id, f"web: subprocess started (pid {pid})")
    return run_id


# ------------------------------------------------------------------ catch-up


def test_catchup_spawns_exactly_one_run_without_blocking_itself(cfg, db, spawned):
    old_id = add_success(db, ago(hours=30))

    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        pass

    runs = [run for run in db.list_scrape_runs() if run["id"] != old_id]
    assert len(runs) == 1  # no phantom row next to the real one
    assert spawned == [(runs[0]["id"], "startup")]
    assert runs[0]["triggered_by"] == "startup"
    assert runs[0]["status"] == "running"


def test_catchup_skipped_when_last_success_is_recent(cfg, db, spawned):
    add_success(db, ago(hours=5))
    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        pass
    assert spawned == []
    assert len(db.list_scrape_runs()) == 1


def test_catchup_counts_a_partial_run(cfg, db, spawned):
    """One source that always fails must not cause a full scrape on every start."""
    add_success(db, ago(hours=72))
    add_finished(db, "partial", ago(hours=5))
    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        pass
    assert spawned == []


def test_catchup_ignores_a_run_where_nothing_worked(cfg, db, spawned):
    add_success(db, ago(hours=72))
    db.insert_scrape_run("startup", "failed", ago(hours=5), ago(hours=5))
    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        pass
    assert len(spawned) == 1


def test_catchup_ignores_a_run_of_one_source_when_more_are_enabled(cfg, db, spawned):
    cfg = replace(cfg, sources={"youthall": True, "hirex": True})
    add_finished(db, "success", ago(hours=72), sources=("youthall", "hirex"))
    add_finished(db, "success", ago(hours=1), sources=("hirex",))
    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        pass
    assert len(spawned) == 1


def test_clearing_the_history_does_not_switch_catchup_off(cfg, db, spawned):
    full = add_finished(db, "partial", ago(hours=72), sources=("youthall", "hirex"))
    add_finished(db, "success", ago(hours=60), sources=("hirex",))
    assert db.delete_scrape_runs() == 1
    assert [run["id"] for run in db.list_scrape_runs()] == [full]
    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        pass
    assert len(spawned) == 1


def test_a_second_scrape_does_not_start_beside_a_live_one(cfg, db, monkeypatch, capsys):
    run_id = add_running(db, LIVE_PID)
    with pytest.raises(scrape_module.ScrapeConflict):
        run_scrape(cfg, triggered_by="scheduled")
    assert len(db.list_scrape_runs()) == 1

    from internhunt import __main__ as cli

    monkeypatch.setattr("internhunt.config.load_config", lambda: cfg)
    assert cli.cmd_scrape(cli.build_parser().parse_args(["scrape"])) == 0
    assert f"run #{run_id} is still going" in capsys.readouterr().out


def test_catchup_skipped_while_a_live_run_exists(cfg, db, spawned):
    add_success(db, ago(hours=30))
    run_id = add_running(db, LIVE_PID)
    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        pass
    assert spawned == []
    assert db.get_scrape_run(run_id)["status"] == "running"


def test_catchup_not_blocked_by_an_orphaned_run(cfg, db, spawned):
    add_success(db, ago(hours=30))
    orphan_id = add_running(db, DEAD_PID)
    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        pass
    assert db.get_scrape_run(orphan_id)["status"] == "failed"
    assert len(spawned) == 1
    assert spawned[0][1] == "startup"


def test_catchup_without_runnable_sources_leaves_no_row(cfg, db, spawned):
    add_success(db, ago(hours=30))
    with TestClient(create_app(replace(cfg, sources={})), base_url="http://127.0.0.1"):
        pass
    assert spawned == []
    assert db.get_running_run() is None
    assert len(db.list_scrape_runs()) == 1


# ------------------------------------------------- reaping through the app


def test_startup_reaps_every_orphaned_run(cfg, db, spawned):
    ids = [add_running(db, DEAD_PID, ago(days=10)) for _ in range(3)]
    db.insert_scrape_source(ids[0], "eleman", "running")

    with TestClient(create_app(cfg), base_url="http://127.0.0.1"):
        for run_id in ids:
            run = db.get_scrape_run(run_id)
            assert run["status"] == "failed"
            assert run["finished_at"]
            assert "marked failed: stale/orphaned run" in run["logs"][-1]["message"]
    assert db.get_scrape_run(ids[0])["sources"][0]["status"] == "failed"


@pytest.mark.parametrize("path", ["/scrape", "/scrape/refresh"])
def test_status_check_reenables_scrape_button(cfg, db, spawned, path):
    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as client:
        # Orphaned *after* startup, so only the status check can reap it.
        run_id = add_running(db, DEAD_PID)
        response = client.get(path)

    assert response.status_code == 200
    button = response.text.split('hx-post="/scrape"')[1].split(">")[0]
    assert "disabled" not in button
    assert 'hx-trigger="every 3s"' not in response.text
    assert db.get_scrape_run(run_id)["status"] == "failed"


def test_live_run_keeps_scrape_button_disabled(cfg, db, spawned):
    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as client:
        add_running(db, LIVE_PID, ago(hours=2))
        response = client.get("/scrape")
    button = response.text.split('hx-post="/scrape"')[1].split(">")[0]
    assert "disabled" in button


@pytest.mark.parametrize("path", ["/scrape/logs/clear", "/api/scrape/logs/clear"])
def test_clear_history_removes_orphaned_runs_but_not_live_ones(cfg, db, spawned, path):
    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as client:
        orphan_id = add_running(db, DEAD_PID)
        live_id = add_running(db, LIVE_PID)
        assert client.post(path).status_code == 200

    assert db.get_scrape_run(orphan_id) is None
    assert db.get_scrape_run(live_id)["status"] == "running"


def test_api_status_poll_reaps_orphaned_run(cfg, db, spawned):
    with TestClient(create_app(cfg), base_url="http://127.0.0.1") as client:
        run_id = add_running(db, DEAD_PID)
        assert client.get(f"/api/scrape/runs/{run_id}").json()["status"] == "failed"


# ------------------------------------------------------------ reaping rules


@pytest.mark.parametrize(
    ("pid", "age", "reaped"),
    [
        (DEAD_PID, {"seconds": 5}, True),
        (LIVE_PID, {"hours": 2}, False),  # slow but alive: leave it
        (LIVE_PID, {"hours": 7}, True),  # past the hard cap (PID reuse)
        (None, {"minutes": 5}, False),  # may not have logged its PID yet
        (None, {"minutes": 45}, True),
    ],
)
def test_reaping_rules(db, pid, age, reaped):
    run_id = add_running(db, pid, ago(**age))
    assert fail_stale_runs(db) == ([run_id] if reaped else [])


def test_scraper_records_its_own_pid_and_it_wins_over_the_launcher(cfg, db, monkeypatch):
    run_id = add_running(db, DEAD_PID)
    run_scrape(replace(cfg, sources={}), run_id=run_id)
    db_messages = [log["message"] for log in db.get_scrape_run(run_id)["logs"]]
    assert f"scrape process started (pid {os.getpid()})" in db_messages

    with db.connection() as conn:
        conn.execute("UPDATE scrape_runs SET status = 'running' WHERE id = ?", (run_id,))
    monkeypatch.setattr(scrape_module, "_pid_alive", lambda pid: pid == os.getpid())
    assert fail_stale_runs(db) == []


def test_reaper_does_not_overwrite_a_run_that_just_finished(db, monkeypatch):
    run_id = add_running(db, DEAD_PID)

    def finishes_then_exits(pid: int) -> bool:
        db.update_scrape_run(run_id, status="success", finished_at=utcnow())
        return False

    monkeypatch.setattr(scrape_module, "_pid_alive", finishes_then_exits)
    assert fail_stale_runs(db) == []
    assert db.get_scrape_run(run_id)["status"] == "success"


def test_pid_alive_against_a_real_process(monkeypatch):
    monkeypatch.undo()  # use the real probe
    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE
    )
    try:
        assert scrape_module._pid_alive(process.pid)
    finally:
        process.communicate(timeout=10)
    assert not scrape_module._pid_alive(process.pid)
