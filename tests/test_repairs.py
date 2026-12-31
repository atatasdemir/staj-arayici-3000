"""One-time repairs of rows stored by earlier versions (repairs.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from internhunt.db import Database
from internhunt.text import strip_job_page_suffix

SUFFIX = " - Arch of Sigma — Türkiye İş İlanları"


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "r.db")
    database.init()
    return database


def _rerun(db: Database) -> None:
    with db.connection() as conn:
        conn.execute("PRAGMA user_version = 0")
    db.init()


def _add(db: Database, title: str, **fields) -> int:
    base = {"company": "Arch of Sigma", "location": "İstanbul", "sources": ["linkedin"]}
    return db.insert_listing({**base, "title": title, **fields})


@pytest.mark.parametrize(
    ("title", "company", "expected"),
    [
        ("Tasarım Stajyeri" + SUFFIX, "Arch of Sigma", "Tasarım Stajyeri"),
        ("Intern - Service - A - B — Kocaeli İş İlanları", "A - B", "Intern - Service"),
        ("Intern - Service - ACME — Kocaeli İş İlanları", "", "Intern - Service"),
        ("Yaz Stajı 2027 - Makine", "ACME", "Yaz Stajı 2027 - Makine"),
    ],
)
def test_strip_job_page_suffix(title, company, expected):
    assert strip_job_page_suffix(title, company) == expected


def test_page_titles_are_cleaned_and_keep_matching(db):
    listing_id = _add(db, "R&amp;D Stajyeri" + SUFFIX)
    _rerun(db)
    assert db.get_listing(listing_id)["title"] == "R&D Stajyeri"
    assert db.get_listing_by_dedupe("Arch of Sigma", "R&D Stajyeri", "İstanbul")["id"] == listing_id


def test_a_stored_twin_is_merged(db):
    long_id = _add(db, "Tasarım Stajyeri" + SUFFIX, url="https://a/1", description="metin")
    clean_id = _add(db, "Tasarım Stajyeri", url="https://a/2", status="expired")
    _rerun(db)
    [row] = db.list_listings()
    assert (row["id"], row["title"], row["description"]) == (clean_id, "Tasarım Stajyeri", "metin")
    assert row["status"] == "new" and long_id != clean_id


def test_the_copy_the_user_worked_with_survives(db):
    long_id = _add(db, "Tasarım Stajyeri" + SUFFIX, status="applied", notes="mülakat")
    _add(db, "Tasarım Stajyeri", description="metin")
    _rerun(db)
    [row] = db.list_listings()
    assert (row["id"], row["title"]) == (long_id, "Tasarım Stajyeri")
    assert (row["status"], row["notes"], row["description"]) == ("applied", "mülakat", "metin")


def test_two_copies_the_user_worked_with_are_left_alone(db):
    _add(db, "Tasarım Stajyeri" + SUFFIX, status="applied")
    _add(db, "Tasarım Stajyeri", status="saved")
    _rerun(db)
    assert len(db.list_listings()) == 2


def test_repairs_run_once(db):
    listing_id = _add(db, "Tasarım Stajyeri" + SUFFIX)
    db.init()  # a new database starts with every repair marked as done
    assert db.get_listing(listing_id)["title"].endswith("İş İlanları")


def test_kariyernet_closing_date_is_no_longer_the_posting_date(db):
    wrong = _add(db, "A", sources=["kariyernet"], posted_date="2027-01-05", deadline="2027-01-05")
    right = _add(db, "B", sources=["kariyernet"], posted_date="2026-12-05", deadline="2027-01-05")
    other = _add(db, "C", sources=["baykar"], posted_date="2027-01-05", deadline="2027-01-05")
    _rerun(db)
    dates = [db.get_listing(listing_id)["posted_date"] for listing_id in (wrong, right, other)]
    assert dates == [None, "2026-12-05", "2027-01-05"]
    assert db.get_listing(wrong)["deadline"] == "2027-01-05"


def test_a_star_becomes_the_saved_status(db):
    ids = {status: _add(db, status, status=status) for status in ("new", "expired", "applied", "ignored")}
    plain = _add(db, "plain")
    with db.connection() as conn:
        conn.execute("UPDATE listings SET starred = 1 WHERE id <> ?", (plain,))
    _rerun(db)
    assert {was: db.get_listing(i)["status"] for was, i in ids.items()} == {
        "new": "saved", "expired": "saved", "applied": "applied", "ignored": "ignored",
    }  # fmt: skip
    assert db.get_listing(plain)["status"] == "new"
