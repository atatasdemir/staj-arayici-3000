"""Scrape engine: upserts, expiry, per-source isolation, subprocess service.

No live network: adapters are stubs (or monkeypatched) and the subprocess
spawn is faked - only the DB side effects are asserted.
"""

from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from internhunt import scrape as scrape_module
from internhunt.config import default_config
from internhunt.db import Database, utcnow
from internhunt.scrape import (
    NoRunnableSources,
    ScrapeConflict,
    SpawnFailure,
    expire_missing,
    fail_stale_runs,
    run_scrape,
    spawn_scrape_process,
    start_scrape_via_subprocess,
    upsert_listing,
)
from internhunt.sources.base import Listing, SourceAdapter, SourceError

OLD = "2020-01-01T00:00:00+00:00"


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "engine.db")
    database.init()
    return database


@pytest.fixture
def cfg(tmp_path: Path):
    return replace(
        default_config(),
        db_path=tmp_path / "engine.db",
        delay_min=0,
        delay_max=0,
        keywords=["staj"],
        cities=["İstanbul"],
        sources={"youthall": True, "kariyernet": True},
    )


def make_listing(**overrides) -> Listing:
    data = dict(
        title="Makine Stajyeri",
        company="Örnek A.Ş.",
        location="İstanbul",
        url="https://example.com/ilan/1",
        apply_url="https://example.com/ilan/1/apply",
        posted_date="2026-11-01",
        deadline="2026-12-01",
        employment_type="Internship",
        description="Gerçek açıklama.",
        contact_email="",
        contact_phone="",
        company_url="https://example.com",
    )
    data.update(overrides)
    return Listing(**data)


class StubGood(SourceAdapter):
    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        return [make_listing()]


class StubBad(SourceAdapter):
    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        raise SourceError("HTTP 429 from stub")


def _patch_adapters(monkeypatch, registry: dict) -> None:
    monkeypatch.setattr(
        scrape_module, "get_adapter_class", lambda source_id: registry.get(source_id)
    )


def _seed_listing(
    db: Database,
    title: str,
    *,
    sources: list[str],
    status: str = "new",
    kind: str = "listing",
) -> int:
    return db.insert_listing(
        {
            "kind": kind,
            "title": title,
            "company": "X",
            "location": "Y",
            "sources": sources,
            "url": f"https://seed.example/{title}",
            "first_seen": OLD,
            "last_seen": OLD,
            "status": status,
        }
    )


# ------------------------------------------------------------------- upsert


def test_upsert_inserts_then_updates_preserving_first_seen(db: Database):
    item = make_listing()
    first_id = upsert_listing(db, item, "youthall")
    with db.connection() as conn:  # age the row so preservation is observable
        conn.execute(
            "UPDATE listings SET first_seen = ? WHERE id = ?", (OLD, first_id)
        )

    assert upsert_listing(db, item, "youthall") == first_id
    row = db.get_listing(first_id)
    assert row["first_seen"] == OLD
    assert row["last_seen"] > OLD
    assert row["sources"] == ["youthall"]
    assert row["status"] == "new"
    assert db.count_listings() == 1


def test_upsert_merges_duplicates_across_sources(db: Database):
    upsert_listing(db, make_listing(), "youthall")
    other_url = "https://other.example.com/ilan/9"
    upsert_listing(db, make_listing(url=other_url), "kariyernet")

    rows = db.list_listings()
    assert len(rows) == 1  # same company|title|location -> one merged row
    assert rows[0]["sources"] == ["youthall", "kariyernet"]
    assert set(rows[0]["source_urls"]) == {
        "https://example.com/ilan/1",
        other_url,
    }


def test_upsert_revives_expired_but_keeps_user_fields(db: Database):
    listing_id = upsert_listing(db, make_listing(), "youthall")
    db.update_listing(listing_id, status="expired", notes="notlar", starred=True)

    upsert_listing(db, make_listing(), "youthall")
    row = db.get_listing(listing_id)
    assert row["status"] == "new"  # seen again -> revived
    assert row["notes"] == "notlar"
    assert row["starred"] is True


def test_upsert_never_touches_workflow_status(db: Database):
    listing_id = upsert_listing(db, make_listing(), "youthall")
    db.update_listing(listing_id, status="applied", notes="başvuruldu")

    upsert_listing(db, make_listing(), "youthall")
    row = db.get_listing(listing_id)
    assert row["status"] == "applied"
    assert row["notes"] == "başvuruldu"


def test_upsert_empty_incoming_fields_do_not_blank_known_data(db: Database):
    listing_id = upsert_listing(db, make_listing(), "youthall")
    degraded = make_listing(
        description="", deadline=None, posted_date=None, apply_url="", company_url=""
    )
    upsert_listing(db, degraded, "youthall")

    row = db.get_listing(listing_id)
    assert row["description"] == "Gerçek açıklama."
    assert row["deadline"] == "2026-12-01"
    assert row["apply_url"] == "https://example.com/ilan/1/apply"


# ------------------------------------------------------------------- expire


def test_expire_missing_only_when_every_source_succeeded(db: Database):
    vanished = _seed_listing(db, "gone", sources=["youthall"])
    applied = _seed_listing(db, "applied", sources=["youthall"], status="applied")
    multi = _seed_listing(db, "multi", sources=["youthall", "kariyernet"])
    other = _seed_listing(db, "other", sources=["kariyernet"])
    watcher = _seed_listing(db, "watch", sources=["youthall"], kind="page_change")

    count = expire_missing(db, seen_ids=set(), successful_sources={"youthall"}, run_started=utcnow())

    assert count == 1
    assert db.get_listing(vanished)["status"] == "expired"
    assert db.get_listing(applied)["status"] == "applied"  # protected
    assert db.get_listing(multi)["status"] == "new"  # kariyernet did not run
    assert db.get_listing(other)["status"] == "new"  # not this source's listing
    assert db.get_listing(watcher)["status"] == "new"  # kind=page_change exempt


def test_expire_never_deletes_and_skips_seen_rows(db: Database):
    seen = _seed_listing(db, "seen", sources=["youthall"])
    _seed_listing(db, "fresh", sources=["youthall"])

    count = expire_missing(
        db, seen_ids={seen}, successful_sources={"youthall"}, run_started=utcnow()
    )
    assert count == 1  # only 'fresh' vanished
    assert db.get_listing(seen)["status"] == "new"
    assert db.count_listings() == 2  # nothing deleted


@pytest.mark.parametrize(
    "kept", [{"status": "saved"}, {"status": "ignored"}, {"starred": True}], ids=str
)
def test_expire_keeps_what_the_user_chose(db: Database, kept):
    listing_id = _seed_listing(db, "kept", sources=["youthall"])
    db.update_listing(listing_id, **kept)
    before = db.get_listing(listing_id)

    assert expire_missing(db, set(), {"youthall"}, utcnow()) == 0
    assert db.get_listing(listing_id) == before


def test_expire_judges_sources_with_a_cutoff_by_age(db: Database):
    """LinkedIn never shows its full list, so only long unseen listings are gone."""
    ids = {
        name: _seed_listing(db, name, sources=sources)
        for name, sources in {
            "old": ["linkedin"],
            "recent": ["linkedin"],
            "old-elsewhere": ["linkedin", "youthall"],
            "old-both": ["linkedin", "kariyernet"],
        }.items()
    }
    db.update_listing(ids["recent"], last_seen="2026-12-10T00:00:00+00:00")

    cutoffs = {"linkedin": "2026-12-01T00:00:00+00:00"}
    assert expire_missing(db, set(), {"kariyernet"}, utcnow(), cutoffs) == 2
    statuses = {name: db.get_listing(listing_id)["status"] for name, listing_id in ids.items()}
    assert statuses == {
        "old": "expired",
        "recent": "new",
        "old-elsewhere": "new",  # youthall was not read, so we do not know
        "old-both": "expired",
    }


class StubLinkedIn(SourceAdapter):
    id = "linkedin"
    skip_expiry = True

    def search(self, keywords, locations):
        return []


@pytest.mark.parametrize("source_id", ["linkedin", "kariyernet"])
@pytest.mark.parametrize(
    ("days", "finds_something", "status"),
    [(30, True, "expired"), (0, True, "new"), (30, False, "new")],
)
def test_run_scrape_expires_paced_sources_by_age(
    cfg, monkeypatch, source_id, days, finds_something, status
):
    """A run that found nothing (e.g. sat out a cooldown) closes nothing."""

    class Paced(SourceAdapter):
        id = source_id
        skip_expiry = True

        def search(self, keywords, locations):
            other = Listing(title="Other intern", company="X", url="https://example.com/other")
            return [other] if finds_something else []

    settings = replace(getattr(cfg, source_id), expire_unseen_days=days)
    cfg = replace(cfg, **{source_id: settings})
    db = Database(cfg.db_path)
    db.init()
    listing_id = _seed_listing(db, "old", sources=[source_id])
    _patch_adapters(monkeypatch, {source_id: Paced})
    run_scrape(cfg, sources=[source_id])
    assert db.get_listing(listing_id)["status"] == status


def test_run_scrape_shows_what_a_working_source_could_not_read(cfg, monkeypatch):
    class HalfBlind(StubLinkedIn):
        def search(self, keywords, locations):
            self.report_problem("no city id for Kocaeli")
            return []

    _patch_adapters(monkeypatch, {"youthall": HalfBlind})
    run = run_scrape(cfg, sources=["youthall"])
    assert run["status"] == "success"
    assert run["sources"][0]["status"] == "success"
    assert run["sources"][0]["error"] == "no city id for Kocaeli"
    assert any(log["level"] == "warning" for log in run["logs"])


def test_expire_is_a_noop_without_successful_sources(db: Database):
    _seed_listing(db, "gone", sources=["youthall"])
    assert expire_missing(db, set(), set(), utcnow()) == 0
    assert expire_missing(db, set(), {"youthall"}, OLD) == 0  # run started before last_seen


# --------------------------------------------------------------- run_scrape


def test_run_scrape_isolates_source_failure(cfg, monkeypatch):
    _patch_adapters(monkeypatch, {"youthall": StubGood, "kariyernet": StubBad})

    run = run_scrape(cfg, triggered_by="manual")

    assert run["status"] == "partial"
    by_source = {row["source"]: row for row in run["sources"]}
    assert by_source["youthall"]["status"] == "success"
    assert by_source["youthall"]["listings_found"] == 1
    assert by_source["kariyernet"]["status"] == "failed"
    assert "HTTP 429" in by_source["kariyernet"]["error"]
    assert run["finished_at"]
    assert any(
        log["level"] == "error" and "HTTP 429" in log["message"] for log in run["logs"]
    )
    # The healthy source still stored its listing.
    assert Database(cfg.db_path).count_listings() == 1


def test_run_scrape_skips_sources_without_adapters(cfg, monkeypatch):
    cfg = replace(cfg, sources={"youthall": True, "pagewatcher": True})
    _patch_adapters(monkeypatch, {"youthall": StubGood})

    run = run_scrape(cfg)

    assert run["status"] == "success"
    by_source = {row["source"]: row for row in run["sources"]}
    assert by_source["youthall"]["status"] == "success"
    assert by_source["pagewatcher"]["status"] == "skipped"


def test_run_scrape_without_enabled_sources_fails(cfg):
    run = run_scrape(replace(cfg, sources={}))
    assert run["status"] == "failed"
    assert any(
        "no enabled sources" in log["message"] for log in run["logs"]
    )


def test_run_scrape_rejects_unknown_source(cfg):
    with pytest.raises(ValueError, match="unknown source"):
        run_scrape(cfg, sources=["nope"])
    assert Database(cfg.db_path).list_scrape_runs() == []  # nothing recorded


def test_run_scrape_expires_vanished_listings(cfg, monkeypatch):
    db = Database(cfg.db_path)
    db.init()
    gone_id = _seed_listing(db, "vanished", sources=["youthall"])
    keep_id = _seed_listing(db, "applied-gone", sources=["youthall"], status="applied")
    _patch_adapters(monkeypatch, {"youthall": StubGood})

    run = run_scrape(cfg, sources=["youthall"])

    assert run["status"] == "success"
    assert db.get_listing(gone_id)["status"] == "expired"
    assert db.get_listing(keep_id)["status"] == "applied"
    assert any("marked expired" in log["message"] for log in run["logs"])
    # The stub's listing is present too.
    assert db.count_listings() == 3


def test_run_scrape_reuses_web_created_run(cfg, monkeypatch):
    db = Database(cfg.db_path)
    db.init()
    run_id = db.insert_scrape_run("manual", "running", utcnow())
    _patch_adapters(monkeypatch, {"youthall": StubGood})
    cfg = replace(cfg, sources={"youthall": True})

    run = run_scrape(cfg, run_id=run_id)

    assert run["id"] == run_id
    assert run["status"] == "success"
    assert len(db.list_scrape_runs()) == 1  # no duplicate row


def test_run_scrape_rejects_finished_run_id(cfg):
    db = Database(cfg.db_path)
    db.init()
    run_id = db.insert_scrape_run("manual", "success", utcnow(), utcnow())
    with pytest.raises(ValueError, match="not running"):
        run_scrape(cfg, run_id=run_id)


# ------------------------------------------------------- concurrent execution


def _adapter(search) -> type[SourceAdapter]:
    """An adapter class whose search() is the given function."""
    return type("StubAdapter", (SourceAdapter,), {"search": search})


def _no_pool(*_args, **_kwargs):
    raise AssertionError("a thread pool was created")


def test_sources_run_concurrently(cfg, monkeypatch):
    spans: dict[str, tuple[float, float]] = {}
    threads: dict[str, threading.Thread] = {}
    clients: dict[str, object] = {}

    def sleeper(name: str) -> type[SourceAdapter]:
        def search(self, keywords, locations):
            started = time.perf_counter()
            time.sleep(0.15)
            spans[name] = (started, time.perf_counter())
            threads[name] = threading.current_thread()
            clients[name] = self.http._client
            return [make_listing(title=f"{name} staj", url=f"https://example.com/{name}")]

        return _adapter(search)

    _patch_adapters(
        monkeypatch, {"youthall": sleeper("youthall"), "kariyernet": sleeper("kariyernet")}
    )

    run = run_scrape(replace(cfg, max_workers=2))

    assert run["status"] == "success"
    (a_start, a_end), (b_start, b_end) = spans.values()
    assert max(a_end, b_end) - min(a_start, b_start) < 0.25  # back to back is >= 0.30
    assert max(a_start, b_start) < min(a_end, b_end)  # both were in flight at once
    assert threads["youthall"] is not threads["kariyernet"]
    assert threading.main_thread() not in threads.values()
    assert clients["youthall"] is not clients["kariyernet"]  # no shared httpx.Client
    assert Database(cfg.db_path).count_listings() == 2


def test_max_workers_1_runs_sequentially_on_the_main_thread(cfg, monkeypatch):
    events: list[tuple[str, str, threading.Thread]] = []

    def tracked(name: str) -> type[SourceAdapter]:
        def search(self, keywords, locations):
            events.append((name, "start", threading.current_thread()))
            time.sleep(0.05)
            events.append((name, "end", threading.current_thread()))
            return []

        return _adapter(search)

    _patch_adapters(
        monkeypatch, {"youthall": tracked("youthall"), "kariyernet": tracked("kariyernet")}
    )
    monkeypatch.setattr(scrape_module, "ThreadPoolExecutor", _no_pool)

    run = run_scrape(replace(cfg, max_workers=1))

    assert run["status"] == "success"
    main = threading.main_thread()
    assert events == [
        ("youthall", "start", main),
        ("youthall", "end", main),
        ("kariyernet", "start", main),
        ("kariyernet", "end", main),
    ]


def test_single_target_does_not_spawn_a_pool(cfg, monkeypatch):
    threads: list[threading.Thread] = []

    def search(self, keywords, locations):
        threads.append(threading.current_thread())
        return []

    _patch_adapters(monkeypatch, {"youthall": _adapter(search)})
    monkeypatch.setattr(scrape_module, "ThreadPoolExecutor", _no_pool)

    run = run_scrape(replace(cfg, max_workers=4), sources=["youthall"])

    assert run["status"] == "success"
    assert threads == [threading.main_thread()]


def test_max_workers_caps_how_many_sources_run_at_once(cfg, monkeypatch):
    lock = threading.Lock()
    running = peak = 0

    def search(self, keywords, locations):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.1)
        with lock:
            running -= 1
        return []

    ids = ["youthall", "kariyernet", "linkedin", "anbean", "eleman"]
    _patch_adapters(monkeypatch, {sid: _adapter(search) for sid in ids})

    run = run_scrape(replace(cfg, max_workers=2, sources=dict.fromkeys(ids, True)))

    assert [row["status"] for row in run["sources"]] == ["success"] * 5
    assert peak == 2


def test_failing_source_does_not_affect_concurrent_siblings(cfg, monkeypatch):
    lines = 60
    healthy_ids = ["youthall", "linkedin", "eleman"]
    all_running = threading.Barrier(4, timeout=10)
    failed = threading.Event()

    def broken(self, keywords, locations):
        all_running.wait()
        failed.set()
        raise SourceError("HTTP 500 from stub")

    def healthy(name: str) -> type[SourceAdapter]:
        def search(self, keywords, locations):
            all_running.wait()
            assert failed.wait(10)  # do the work after the sibling has blown up
            db = Database(cfg.db_path)
            url = f"https://{name}.example/careers"
            for i in range(lines):
                self.log(f"{name} line {i}")
                db.upsert_pagewatcher_state(url, "hash", str(i))
                assert db.get_pagewatcher_state(url) == ("hash", str(i))
            return [make_listing(title=f"{name} staj", url=f"https://example.com/{name}")]

        return _adapter(search)

    registry = {name: healthy(name) for name in healthy_ids}
    registry["kariyernet"] = _adapter(broken)
    _patch_adapters(monkeypatch, registry)

    run = run_scrape(replace(cfg, max_workers=4, sources=dict.fromkeys(registry, True)))

    assert run["status"] == "partial"
    rows = {row["source"]: row for row in run["sources"]}
    assert rows["kariyernet"]["status"] == "failed"
    assert "HTTP 500 from stub" in rows["kariyernet"]["error"]
    for name in healthy_ids:
        assert rows[name]["status"] == "success", rows[name]["error"]
        assert rows[name]["listings_found"] == 1
        written = [log for log in run["logs"] if log["message"].startswith(f"{name} line ")]
        assert len(written) == lines
        assert {log["source"] for log in written} == {name}
    assert not any("locked" in log["message"] for log in run["logs"])
    assert Database(cfg.db_path).count_listings() == 3


def test_each_source_is_stored_as_soon_as_it_finishes(cfg, monkeypatch):
    """/scrape polls the DB: a fast source must show up while a slow one still runs."""
    seen: dict = {}

    def fast(self, keywords, locations):
        return [make_listing()]

    def slow(self, keywords, locations):
        db = Database(cfg.db_path)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            rows = db.list_scrape_runs(limit=1)[0]["sources"]
            statuses = {row["source"]: (row["status"], row["listings_found"]) for row in rows}
            if statuses["youthall"][0] == "success":
                seen["statuses"] = statuses
                seen["listings"] = db.count_listings()
                break
            time.sleep(0.02)
        return []

    _patch_adapters(monkeypatch, {"youthall": _adapter(fast), "kariyernet": _adapter(slow)})

    run_scrape(replace(cfg, max_workers=2))

    assert seen == {
        "statuses": {"youthall": ("success", 1), "kariyernet": ("running", 0)},
        "listings": 1,
    }


@pytest.mark.parametrize("max_workers", [1, 2])
def test_listing_found_by_two_sources_merges_the_same_way_whoever_finishes_last(
    cfg, monkeypatch, max_workers
):
    def source(site: str, seconds: float) -> type[SourceAdapter]:
        def search(self, keywords, locations):
            time.sleep(seconds)
            return [make_listing(url=f"https://{site}.example/ilan", description=f"from {site}")]

        return _adapter(search)

    # youthall is first in config order but, when run in parallel, finishes last.
    _patch_adapters(
        monkeypatch, {"youthall": source("youthall", 0.3), "kariyernet": source("kariyernet", 0)}
    )

    run_scrape(replace(cfg, max_workers=max_workers))

    [listing] = Database(cfg.db_path).list_listings()
    assert set(listing["sources"]) == {"youthall", "kariyernet"}
    assert listing["url"] == "https://kariyernet.example/ilan"
    assert listing["description"] == "from kariyernet"


def test_expiry_runs_after_all_sources_finish_and_honours_skip_expiry(
    cfg, db: Database, monkeypatch
):
    partial_id = _seed_listing(db, "unsearched", sources=["youthall"])
    gone_id = _seed_listing(db, "gone", sources=["kariyernet"])
    while_still_running: list[str] = []

    def complete_and_fast(self, keywords, locations):
        return []

    def partial_and_slow(self, keywords, locations):
        self.skip_expiry = True
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            rows = db.list_scrape_runs(limit=1)[0]["sources"]
            if any(r["source"] == "kariyernet" and r["status"] == "success" for r in rows):
                while_still_running.append(db.get_listing(gone_id)["status"])
                break
            time.sleep(0.02)
        return []

    _patch_adapters(
        monkeypatch,
        {"youthall": _adapter(partial_and_slow), "kariyernet": _adapter(complete_and_fast)},
    )

    run = run_scrape(replace(cfg, max_workers=2))

    assert run["status"] == "success"
    assert while_still_running == ["new"]  # nothing expired while a source was out
    assert db.get_listing(gone_id)["status"] == "expired"
    assert db.get_listing(partial_id)["status"] == "new"  # flag came back from the worker


# --------------------------------------------------- subprocess integration


def test_fail_stale_runs_marks_dead_process(db: Database):
    two_hours_ago = (
        datetime.now(timezone.utc) - timedelta(hours=2)
    ).isoformat(timespec="seconds")
    stale_id = db.insert_scrape_run("manual", "running", two_hours_ago)
    assert fail_stale_runs(db) == [stale_id]

    stale = db.get_scrape_run(stale_id)
    assert stale["status"] == "failed"
    assert stale["finished_at"]
    assert any("still 'running'" in log["message"] for log in stale["logs"])

    fresh_id = db.insert_scrape_run("manual", "running", utcnow())
    assert fail_stale_runs(db) == []
    assert db.get_scrape_run(fresh_id)["status"] == "running"


def test_start_scrape_conflicts_with_active_run(db: Database, cfg):
    run_id = db.insert_scrape_run("manual", "running", utcnow())
    with pytest.raises(ScrapeConflict) as excinfo:
        start_scrape_via_subprocess(db, cfg)
    assert excinfo.value.run_id == run_id
    assert len(db.list_scrape_runs()) == 1  # no second row


def test_start_scrape_requires_a_runnable_source(db: Database, cfg):
    # No sources enabled should raise NoRunnableSources.
    with pytest.raises(NoRunnableSources):
        start_scrape_via_subprocess(db, replace(cfg, sources={}))
    assert db.list_scrape_runs() == []  # nothing created

    # With sources enabled including youthside (which now has an adapter),
    # the scrape should proceed without raising NoRunnableSources.
    # The cfg fixture has youthside_slugs=['anadolu-isuzu'] so the adapter
    # can run; the run will be isolated per-source.
    result = start_scrape_via_subprocess(db, replace(cfg, sources={"youthside": True}))
    run = db.get_scrape_run(result)
    assert run["status"] == "running"


def test_start_scrape_spawns_subprocess_and_logs_pid(db: Database, cfg, monkeypatch):
    monkeypatch.setattr(
        scrape_module,
        "spawn_scrape_process",
        lambda run_id, triggered_by="manual": 4242,
    )
    run_id = start_scrape_via_subprocess(db, replace(cfg, sources={"youthall": True}))

    run = db.get_scrape_run(run_id)
    assert run["status"] == "running"
    assert run["triggered_by"] == "manual"
    assert any("pid 4242" in log["message"] for log in run["logs"])


def test_start_scrape_spawn_failure_marks_run_failed(db: Database, cfg, monkeypatch):
    def boom(run_id: int, triggered_by: str = "manual") -> int:
        raise OSError("cannot spawn")

    monkeypatch.setattr(scrape_module, "spawn_scrape_process", boom)
    with pytest.raises(SpawnFailure, match="cannot spawn"):
        start_scrape_via_subprocess(db, replace(cfg, sources={"youthall": True}))

    run = db.list_scrape_runs()[0]
    assert run["status"] == "failed"
    assert any(
        log["level"] == "error" and "cannot spawn" in log["message"]
        for log in run["logs"]
    )


def test_spawn_scrape_process_builds_the_cli_command(monkeypatch):
    captured: dict = {}

    class FakeProcess:
        pid = 999

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(scrape_module.subprocess, "Popen", fake_popen)

    assert spawn_scrape_process(7, "scheduled") == 999
    command = captured["command"]
    assert command[1:4] == ["-m", "internhunt", "scrape"]
    assert command[command.index("--run-id") + 1] == "7"
    assert command[command.index("--triggered-by") + 1] == "scheduled"
    # Progress goes to SQLite, not to pipes that could fill up and block.
    assert captured["kwargs"]["stdout"] is subprocess.DEVNULL
    assert captured["kwargs"]["stderr"] is subprocess.DEVNULL
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL



def test_run_scrape_passes_slugs_to_youthside_and_watchers_to_pagewatcher(cfg, monkeypatch):
    """scrape.py must pass youthside_slugs to YouthsideAdapter and watchers to PageWatcherAdapter."""
    
    captured_youthside_kwargs = {}
    captured_pagewatcher_kwargs = {}
    
    class StubYouthside:
        def __init__(self, http, log=None, slugs=None):
            captured_youthside_kwargs['slugs'] = slugs
            self.log = log
        
        def search(self, keywords, locations):
            return []
        
        def close(self):
            pass
    
    class StubPageWatcher:
        def __init__(self, http, log=None, watchers=None, db=None):
            captured_pagewatcher_kwargs['watchers'] = watchers
            self.log = log
        
        def search(self, keywords, locations):
            return []
        
        def close(self):
            pass
    
    _patch_adapters(monkeypatch, {
        'youthside': StubYouthside,
        'pagewatcher': StubPageWatcher,
    })
    
    cfg = replace(cfg, sources={'youthside': True, 'pagewatcher': True})
    cfg = replace(cfg, youthside_slugs=['test-slug-1', 'test-slug-2'])
    cfg = replace(cfg, watchers=[{'name': 'test-company', 'url': 'http://example.com', 'css_selector': None}])
    
    run = run_scrape(cfg, triggered_by='manual')
    
    assert captured_youthside_kwargs['slugs'] == ['test-slug-1', 'test-slug-2']
    assert captured_pagewatcher_kwargs['watchers'] == [{'name': 'test-company', 'url': 'http://example.com', 'css_selector': None}]



def test_pagewatcher_writes_state_and_creates_page_change_listing(cfg, tmp_path):
    """pagewatcher must write to pagewatchers table and create page_change listing on change."""
    from internhunt.db import Database
    
    db = Database(tmp_path / "engine.db")
    db.init()
    
    # Mock HTTP response that changes on second call
    mock_responses = [
        '<html><body><p>Company A careers: We are hiring!</p></body></html>',
        '<html><body><p>Company A careers: We are hiring! New position open!</p></body></html>',
    ]
    call_count = [0]
    
    class MockHttp:
        def get(self, url, **kwargs):
            resp = type('Resp', (), {'text': mock_responses[min(call_count[0], len(mock_responses)-1)]})()
            call_count[0] += 1
            return resp
    
    # First run: store initial state
    from internhunt.sources.pagewatcher import PageWatcherAdapter
    
    watchers = [{'name': 'Company A', 'url': 'http://example.com/careers', 'css_selector': None}]
    adapter = PageWatcherAdapter(MockHttp(), log=lambda m, l=None: None, watchers=watchers, db=db)
    
    listings1 = adapter.search([], [])
    assert len(listings1) == 0  # First run: no change, just store state
    
    # Verify state was written to pagewatchers table
    state = db.get_pagewatcher_state('http://example.com/careers')
    assert state is not None, "pagewatchers table should have state after first run"
    assert state[0] != '', "last_hash should be non-empty"
    
    # Second run: content changed
    adapter2 = PageWatcherAdapter(MockHttp(), log=lambda m, l=None: None, watchers=watchers, db=db)
    listings2 = adapter2.search([], [])
    
    assert len(listings2) == 1, "Second run should create a page_change listing"
    assert listings2[0].kind == "page_change"
    assert "Company A" in listings2[0].title
    
    # The new state is saved only once the listing is: a run that dies in
    # between must report the change again.
    assert db.get_pagewatcher_state('http://example.com/careers') == state
    adapter2.after_store()
    state2 = db.get_pagewatcher_state('http://example.com/careers')
    assert state2[0] != state[0], "hash should have changed on second run"


def test_pagewatcher_raises_error_when_all_urls_fail(cfg, tmp_path):
    """pagewatcher must raise SourceError if all URLs fail to fetch."""
    from internhunt.db import Database
    from internhunt.sources.base import SourceError
    
    db = Database(tmp_path / "engine.db")
    db.init()
    
    class FailingHttp:
        def get(self, url, **kwargs):
            raise SourceError("connection refused")
    
    watchers = [
        {'name': 'Company A', 'url': 'http://example.com/a', 'css_selector': None},
        {'name': 'Company B', 'url': 'http://example.com/b', 'css_selector': None},
    ]
    
    from internhunt.sources.pagewatcher import PageWatcherAdapter
    adapter = PageWatcherAdapter(FailingHttp(), log=lambda m, l=None: None, watchers=watchers, db=db)
    
    try:
        adapter.search([], [])
        raise AssertionError("Should have raised SourceError")
    except SourceError as e:
        assert "all 2 watched URLs failed" in str(e)


def test_a_page_change_is_news_even_after_the_last_one_was_dismissed(db: Database):
    change = Listing(title="Page changed: X", company="X", url="https://x.test", kind="page_change")
    listing_id = upsert_listing(db, change, "pagewatcher")
    with db.connection() as conn:
        conn.execute("UPDATE listings SET status = 'ignored', notes = 'n', first_seen = ?", (OLD,))
    change.description = "başvurular açıldı"
    assert upsert_listing(db, change, "pagewatcher") == listing_id
    row = db.get_listing(listing_id)
    assert (row["status"], row["notes"], row["description"]) == ("new", "n", "başvurular açıldı")
    assert row["first_seen"] > OLD


def test_a_dismissed_listing_stays_dismissed(db: Database):
    item = make_listing()
    listing_id = upsert_listing(db, item, "youthall")
    db.update_listing(listing_id, status="ignored")
    upsert_listing(db, item, "youthall")
    assert db.get_listing(listing_id)["status"] == "ignored"


@pytest.mark.parametrize(("deadline", "status"), [("2099-01-01", "new"), ("2020-01-01", "expired")])
def test_age_does_not_expire_a_listing_before_its_deadline(db: Database, deadline, status):
    listing_id = _seed_listing(db, "old", sources=["linkedin"])
    with db.connection() as conn:
        conn.execute("UPDATE listings SET deadline = ?", (deadline,))
    expire_missing(db, set(), set(), utcnow(), {"linkedin": utcnow()})
    assert db.get_listing(listing_id)["status"] == status


def test_after_store_runs_once_the_listings_are_stored(cfg, monkeypatch):
    stored: list[int] = []

    class Watcher(StubGood):
        def after_store(self):
            stored.append(Database(cfg.db_path).count_listings())

    _patch_adapters(monkeypatch, {"youthall": Watcher})
    run_scrape(cfg, sources=["youthall"])
    assert stored == [1]
