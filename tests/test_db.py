"""Database layer: schema, WAL, listing CRUD/filters, scrape status/log tables."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest
from starlette.datastructures import QueryParams

from internhunt.db import Database, make_dedupe_key, parse_listing_filters, utcnow
from internhunt.fake import seed_demo


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "unit.db")
    database.init()
    return database


def test_init_creates_schema_with_wal(tmp_path: Path):
    db = Database(tmp_path / "fresh.db")
    assert db.init() is True  # newly created
    assert db.init() is False  # already exists
    with db.connection() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert mode == "wal"
    assert {"listings", "scrape_runs", "scrape_sources", "scrape_logs"} <= tables


def test_new_connections_enable_wal_and_a_busy_timeout(tmp_path: Path):
    path = tmp_path / "plain.db"
    with closing(sqlite3.connect(path)) as plain:
        plain.execute("CREATE TABLE t (x)")
        assert plain.execute("PRAGMA journal_mode").fetchone()[0] == "delete"

    seen: list[tuple[str, int]] = []

    def probe() -> None:
        with Database(path).connection() as conn:
            seen.append(
                (
                    conn.execute("PRAGMA journal_mode").fetchone()[0],
                    conn.execute("PRAGMA busy_timeout").fetchone()[0],
                )
            )

    probe()
    worker = threading.Thread(target=probe)
    worker.start()
    worker.join()
    assert seen == [("wal", 5000), ("wal", 5000)]


def test_logs_and_pagewatcher_state_from_many_threads(db: Database):
    run_id = db.insert_scrape_run("manual", "running", utcnow())
    threads, rounds = 8, 40
    start = threading.Barrier(threads, timeout=10)
    errors: list[Exception] = []

    def work(n: int) -> None:
        url = f"https://example.com/{n}"
        start.wait()
        try:
            for i in range(rounds):
                db.insert_scrape_log(run_id, f"{n}:{i}", source=str(n))
                db.upsert_pagewatcher_state(url, "hash", str(i))
                assert db.get_pagewatcher_state(url) == ("hash", str(i))
        except Exception as exc:
            errors.append(exc)

    workers = [threading.Thread(target=work, args=(n,)) for n in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    assert errors == []
    assert len(db.get_scrape_run(run_id)["logs"]) == threads * rounds


def test_insert_get_update_listing(db: Database):
    listing_id = db.insert_listing(
        {
            "title": "Makine Staj",
            "company": "Ford",
            "location": "Izmir",
            "sources": ["youthall", "kariyernet"],
            "source_urls": ["https://example.com/1"],
            "url": "https://example.com/1",
            "status": "new",
        }
    )
    listing = db.get_listing(listing_id)
    assert listing["sources"] == ["youthall", "kariyernet"]
    assert listing["source_urls"] == ["https://example.com/1"]
    assert listing["status"] == "new"
    assert listing["starred"] is False
    assert listing["dedupe_key"] == "ford|makine staj|izmir"
    assert listing["first_seen"] and listing["last_seen"]

    updated = db.update_listing(listing_id, status="applied", starred=True, notes="not alındı")
    assert updated["status"] == "applied"
    assert updated["starred"] is True
    assert updated["notes"] == "not alındı"

    assert db.get_listing(999_999) is None
    assert db.update_listing(999_999, status="new") is None


def test_invalid_status_rejected(db: Database):
    listing_id = db.insert_listing({"title": "X", "url": "https://example.com/x"})
    with pytest.raises(ValueError, match="invalid status"):
        db.update_listing(listing_id, status="bogus")


def test_dedupe_key_unique_across_sources(db: Database):
    first = db.insert_listing(
        {"title": "Staj", "company": "Ford", "location": "Izmir",
         "url": "https://a.example/1"}
    )
    assert first
    # Same program posted on another site: same normalized key -> rejected.
    with pytest.raises(sqlite3.IntegrityError):
        db.insert_listing(
            {"title": "Staj", "company": "Ford", "location": "Izmir",
             "url": "https://b.example/2"}
        )


def test_same_url_never_stored_twice(db: Database):
    db.insert_listing({"title": "Staj A", "company": "X", "url": "https://a.example/1"})
    with pytest.raises(sqlite3.IntegrityError):
        db.insert_listing({"title": "Staj B", "company": "Y", "url": "https://a.example/1"})


def test_make_dedupe_key_normalizes():
    key = make_dedupe_key("  Ford   Otosan ", "STAJ", "İzmir")
    assert key.startswith("ford otosan|staj|")
    assert "İ" not in key  # casefolded


def test_list_filters(db: Database):
    db.insert_listing({"title": "Üretim Staj", "company": "Renault", "location": "Bursa",
                       "sources": ["youthall"], "url": "https://a.example/1",
                       "status": "new"})
    db.insert_listing({"title": "Tasarım Staj", "company": "Arçelik", "location": "İstanbul",
                       "sources": ["kariyernet"], "url": "https://a.example/2",
                       "status": "applied", "starred": True})
    db.insert_listing({"title": "Mekanik Staj", "company": "ASELSAN", "location": "Ankara",
                       "sources": ["youthall", "anbean"], "url": "https://a.example/3",
                       "status": "new"})

    assert len(db.list_listings()) == 3
    assert len(db.list_listings(q="tasarım")) == 1
    assert len(db.list_listings(source=["youthall"])) == 2
    assert len(db.list_listings(source=["youthall", "kariyernet"])) == 3
    assert len(db.list_listings(city="Bursa")) == 1
    assert len(db.list_listings(status="new")) == 2
    assert len(db.list_listings(new_only=True)) == 2
    assert len(db.list_listings(starred=True)) == 1
    assert len(db.list_listings(starred=False)) == 2

    by_title = db.list_listings(sort="title", order="asc")
    assert [item["title"] for item in by_title] == [
        "Mekanik Staj", "Tasarım Staj", "Üretim Staj",
    ]
    # Unknown sort column falls back instead of raising.
    assert len(db.list_listings(sort="evil; DROP TABLE listings")) == 3


def test_parse_listing_filters():
    parsed = parse_listing_filters(QueryParams({"q": " staj ", "status": "new", "starred": "true"}))
    assert parsed["q"] == "staj"
    assert parsed["status"] == "new"
    assert parsed["starred"] is True
    assert parsed["new_only"] is False
    assert parsed["sort"] == "first_seen"

    empty = parse_listing_filters(QueryParams({}))
    assert empty["status"] is None
    assert empty["starred"] is None
    assert parse_listing_filters(QueryParams({"starred": "false"}))["starred"] is False
    assert parse_listing_filters(QueryParams({"new_only": "on"}))["new_only"] is True


def test_scrape_status_and_log_tables(db: Database):
    started = utcnow()
    run_id = db.insert_scrape_run("manual", "running", started)
    db.insert_scrape_source(run_id, "youthall", "success", listings_found=7,
                            started_at=started, finished_at=started)
    db.insert_scrape_source(run_id, "kariyernet", "failed", error="HTTP 429",
                            started_at=started, finished_at=started)
    db.insert_scrape_log(run_id, "kariyernet: HTTP 429", source="kariyernet",
                         level="error")

    runs = db.list_scrape_runs()
    assert len(runs) == 1
    assert runs[0]["status"] == "running"
    assert {s["source"] for s in runs[0]["sources"]} == {"youthall", "kariyernet"}
    assert runs[0]["logs"][0]["level"] == "error"

    detail = db.get_scrape_run(run_id)
    assert detail is not None and detail["triggered_by"] == "manual"
    assert db.get_scrape_run(999_999) is None

    assert db.last_successful_scrape() is None  # running is not success


def test_last_successful_scrape(db: Database):
    db.insert_scrape_run("demo", "failed", "2026-01-01T00:00:00+00:00",
                         "2026-01-01T00:05:00+00:00")
    db.insert_scrape_run("demo", "success", "2026-01-02T00:00:00+00:00",
                         "2026-01-02T00:05:00+00:00")
    db.insert_scrape_run("demo", "success", "2026-01-03T00:00:00+00:00",
                         "2026-01-03T00:05:00+00:00")
    assert db.last_successful_scrape() == "2026-01-03T00:05:00+00:00"


def test_seed_demo_populates_listings_and_history(db: Database):
    seed_demo(db)
    assert db.count_listings() >= 10
    assert any(item["kind"] == "page_change" for item in db.list_listings())
    statuses = {item["status"] for item in db.list_listings()}
    assert {"new", "applied", "expired"} <= statuses
    assert len(db.list_listings(source=["youthall"])) >= 1
    runs = db.list_scrape_runs()
    assert len(runs) == 2
    assert db.last_successful_scrape() is not None


def test_delete_scrape_run(db: Database):
    run_id = db.insert_scrape_run("manual", "success", "2026-01-01T00:00:00+00:00")
    db.insert_scrape_log(run_id, "test message")
    db.insert_scrape_source(run_id, "youthall", "success")

    assert db.delete_scrape_run(run_id) is True
    assert db.get_scrape_run(run_id) is None
    # Logs and sources should be cascaded
    with db.connection() as conn:
        logs = conn.execute("SELECT * FROM scrape_logs WHERE run_id = ?", (run_id,)).fetchall()
        sources = conn.execute("SELECT * FROM scrape_sources WHERE run_id = ?", (run_id,)).fetchall()
    assert len(logs) == 0
    assert len(sources) == 0


def test_delete_scrape_run_never_deletes_running(db: Database):
    run_id = db.insert_scrape_run("manual", "running", "2026-01-01T00:00:00+00:00")
    assert db.delete_scrape_run(run_id) is False
    assert db.get_scrape_run(run_id) is not None


def test_delete_scrape_runs_clear_all(db: Database):
    db.insert_scrape_run("manual", "success", "2026-01-01T00:00:00+00:00")
    db.insert_scrape_run("manual", "success", "2026-01-02T00:00:00+00:00")
    db.insert_scrape_run("manual", "failed", "2026-01-03T00:00:00+00:00")

    deleted = db.delete_scrape_runs(keep_latest=0)
    assert deleted == 3
    assert len(db.list_scrape_runs()) == 0


def test_delete_scrape_runs_keeps_latest_n(db: Database):
    db.insert_scrape_run("manual", "success", "2026-01-01T00:00:00+00:00")
    db.insert_scrape_run("manual", "success", "2026-01-02T00:00:00+00:00")
    db.insert_scrape_run("manual", "success", "2026-01-03T00:00:00+00:00")

    deleted = db.delete_scrape_runs(keep_latest=2)
    assert deleted == 1
    remaining = db.list_scrape_runs()
    assert len(remaining) == 2


def test_delete_scrape_runs_protects_running(db: Database):
    db.insert_scrape_run("manual", "success", "2026-01-01T00:00:00+00:00")
    db.insert_scrape_run("manual", "running", "2026-01-02T00:00:00+00:00")

    deleted = db.delete_scrape_runs(keep_latest=0)
    assert deleted == 1  # only the completed run
    remaining = db.list_scrape_runs()
    assert len(remaining) == 1
    assert remaining[0]["status"] == "running"


def _titles(db: Database, **filters) -> set[str]:
    return {item["title"] for item in db.list_listings(**filters)}


@pytest.mark.parametrize("q", ["muhendis", "MÜHENDİS", "stajı makine", "ISTANBUL makine"])
def test_search_ignores_turkish_letters_case_and_word_order(db: Database, q):
    db.insert_listing({"title": "Makine Mühendisi", "location": "İstanbul", "description": "Yaz stajı"})
    db.insert_listing({"title": "Pazarlama Stajı", "location": "İstanbul"})
    assert _titles(db, q=q) == {"Makine Mühendisi"}


def test_city_filter_keeps_listings_that_name_no_city(db: Database):
    for location in (
        "Istanbul", "Greater İstanbul", "", "Türkiye", "TR", "Kocaeli (Tümü) +4 il daha", "Ankara",
    ):
        db.insert_listing({"title": location or "none", "location": location})
    assert _titles(db, city="İstanbul") == {
        "Istanbul", "Greater İstanbul", "none", "Türkiye", "TR", "Kocaeli (Tümü) +4 il daha",
    }


def test_title_sort_follows_turkish_letters(db: Database):
    for title in ("Zorlu", "Çimsa", "İnsan", "Arçelik"):
        db.insert_listing({"title": title})
    ordered = [item["title"] for item in db.list_listings(sort="title", order="asc")]
    assert ordered == ["Arçelik", "Çimsa", "İnsan", "Zorlu"]
