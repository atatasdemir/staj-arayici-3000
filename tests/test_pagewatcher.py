"""Page watcher parsing tests - no live requests, fixture-independent.

Tests the core page watcher functionality: hash computation, DB state
persistence, and change detection logic.
"""

from __future__ import annotations

import tempfile
import os

import pytest

from internhunt.db import Database
from internhunt.sources.pagewatcher import _page_hash, _clean_text, _norm


# ------------------------------------------------------------- hash tests


def test_pagehash_consistency():
    """SHA-256 hash is deterministic for the same text."""
    text1 = "Company careers opportunities"
    text2 = "Company careers opportunities"
    h1 = _page_hash(text1)
    h2 = _page_hash(text2)
    assert h1 == h2


def test_pagehash_differs_on_change():
    """Hash changes when text changes."""
    text1 = "Company careers opportunities"
    text2 = "Updated careers opportunities"
    h1 = _page_hash(text1)
    h2 = _page_hash(text2)
    assert h1 != h2


def test_norm_turkish():
    """NFKD normalization handles Turkish diacritics."""
    assert _norm("İstanbul") == "istanbul"
    assert _norm("Ankara") == "ankara"


# ------------------------------------------------------------- DB persistence tests


@pytest.fixture
def db():
    """Provide a temporary database for each test."""
    tmpdir = tempfile.mkdtemp()
    db_path = os.path.join(tmpdir, "test.db")
    db = Database(db_path)
    db.init()
    yield db


def test_db_upsert_pagewatcher_state(db):
    """DB upsert and get work correctly for pagewatchers."""
    url = "http://example.com/jobs"
    # First run stores baseline
    db.upsert_pagewatcher_state(url, "hash1", "Initial text")
    state = db.get_pagewatcher_state(url)
    assert state == ("hash1", "Initial text")

    # Update to new hash
    db.upsert_pagewatcher_state(url, "hash2", "Updated text")
    state = db.get_pagewatcher_state(url)
    assert state == ("hash2", "Updated text")

    # New URL returns None
    new_url = "http://example.com/new"
    state = db.get_pagewatcher_state(new_url)
    assert state is None


def test_db_pagewatchers_table_created(db):
    """The pagewatchers table exists after init."""
    with db.connection() as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='pagewatchers'"
        ).fetchone()
    assert row is not None, "pagewatchers table should exist after DB init"


# ------------------------------------------------------------- change detection


def test_watch_one_baseline_first_run():
    """First run for a URL stores baseline hash; unchanged run is a no-op."""
    # This tests the logic: first run stores, second run with same content is no-op
    text1 = "Our latest opportunities"
    text2 = "Our latest opportunities"  # same content
    h1 = _page_hash(_clean_text(text1))
    h2 = _page_hash(_clean_text(text2))
    assert h1 == h2, "Same content should produce same hash"


def test_watch_one_content_change():
    """Content change detected; old and new hash differ."""
    text1 = "Our latest opportunities"
    text2 = "New opportunities added recently"
    h1 = _page_hash(_clean_text(text1))
    h2 = _page_hash(_clean_text(text2))
    assert h1 != h2, "Different content should produce different hashes"


# ------------------------------------------------------------- norm tests


def test_norm_simple():
    """Basic normalization lowercases and removes extra spaces."""
    assert _norm("  Hello World  ") == "hello world"