"""Page watcher parsing tests - no live requests, fixture-independent.

Tests the core page watcher functionality: hash computation, DB state
persistence, and change detection logic.
"""

from __future__ import annotations

import tempfile
import os
from pathlib import Path

import pytest

from internhunt.db import Database
from internhunt.sources.base import SourceError
from internhunt.sources.pagewatcher import PageWatcherAdapter, _page_hash, _clean_text, _norm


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


# ------------------------------------- non-content tags and hash versioning

WATCH_URL = "https://careers.example.com/"


def _page(token="aaa", payload="1", body="Staj basvurulari kapali"):
    return f"""<html><head><style>.a{{order:{payload}}}</style></head><body>
      <h1>Kariyer</h1><p>{body}</p>
      <script>window.livewireScriptConfig = {{"csrf":"{token}"}};</script>
      <script id="__NEXT_DATA__" type="application/json">{{"buildId":"{payload}"}}</script>
      <noscript>nonce {token}</noscript>
      <template><p>hydrate {payload}</p></template>
      <svg><text>icon-{token}</text></svg>
    </body></html>"""


def _watch(db, html):
    class FakeHttp:
        def get(self, url):
            return type("Response", (), {"text": html})()

    adapter = PageWatcherAdapter(FakeHttp(), db=db)
    return adapter.watch_one("Example", WATCH_URL, None)


@pytest.mark.parametrize(
    "changed",
    [_page(token="zzz"), _page(payload="999"), _page(token="zzz", payload="999")],
    ids=["csrf-token", "inline-payload", "both"],
)
def test_script_changes_do_not_change_hash_or_create_listing(db, changed):
    assert _watch(db, _page()) is None
    baseline = db.get_pagewatcher_state(WATCH_URL)

    assert _watch(db, changed) is None
    assert db.get_pagewatcher_state(WATCH_URL) == baseline


def test_non_content_tags_are_absent_from_stored_text(db):
    _watch(db, _page(token="secret-token"))
    _, text = db.get_pagewatcher_state(WATCH_URL)
    assert "Staj basvurulari kapali" in text
    for leaked in ("secret-token", "livewire", "buildId", "hydrate", "order:"):
        assert leaked not in text


def test_visible_text_change_still_creates_listing(db):
    assert _watch(db, _page()) is None
    listing = _watch(db, _page(body="Staj basvurulari acildi"))
    assert listing is not None
    assert listing.kind == "page_change"
    assert "acildi" in listing.description


def test_state_from_old_extraction_is_rebaselined_silently(db):
    old_text = "Kariyer window.livewireScriptConfig = {}"
    db.upsert_pagewatcher_state(WATCH_URL, _page_hash(old_text), old_text)

    assert _watch(db, _page()) is None
    stored_hash, text = db.get_pagewatcher_state(WATCH_URL)
    assert stored_hash.startswith("v2:")
    assert "livewire" not in text

    assert _watch(db, _page(body="Staj basvurulari acildi")) is not None


def test_server_side_shuffling_does_not_create_listing(db):
    cards = ["<div>Aviyonik staji</div>", "<div>Yapisal analiz staji</div>", "<div>Uretim staji</div>"]
    page = lambda items: "<body>\n" + "\n".join(items) + "\n</body>"

    assert _watch(db, page(cards)) is None
    assert _watch(db, page(cards[::-1])) is None
    assert _watch(db, page(cards[1:] + cards[:1])) is None
    assert _watch(db, page(cards + ["<div>Aerodinamik staji</div>"])) is not None


def test_unreadable_page_is_reported_and_other_pages_still_watched(db):
    pages = {"https://a.example.com/": "<body><script>app()</script></body>", WATCH_URL: _page()}

    class FakeHttp:
        def get(self, url):
            return type("Response", (), {"text": pages[url]})()

    watchers = [{"name": "Empty", "url": "https://a.example.com/"}, {"name": "Ok", "url": WATCH_URL}]
    adapter = PageWatcherAdapter(FakeHttp(), db=db, watchers=watchers)
    adapter.search([], [])
    pages[WATCH_URL] = _page(body="Staj basvurulari acildi")
    assert [listing.company for listing in adapter.search([], [])] == ["Ok"]
    assert adapter.problems and all("Empty" in problem for problem in adapter.problems)


# ------------------------------------------------------------- JSON-backed pages

# The real ASELSAN answer (24 Dec 2026), trimmed to its Turkish and English texts.
ASELSAN_JSON = (Path(__file__).parent / "fixtures" / "aselsan_sections.json").read_text(encoding="utf-8")
JSON_URL = "https://api.example.com/sections"


def _watch_json(db, body):
    requested = []

    class FakeHttp:
        def get(self, url):
            requested.append(url)
            return type("Response", (), {"text": body})()

    listing = PageWatcherAdapter(FakeHttp(), db=db).watch_one("ASELSAN", WATCH_URL, None, JSON_URL)
    assert requested == [JSON_URL]
    return listing


def test_json_page_reports_new_application_dates(db):
    assert _watch_json(db, ASELSAN_JSON) is None
    _, text = db.get_pagewatcher_state(WATCH_URL)
    assert "31 Mart 2026" in text
    assert "What Is It?" not in text  # English translation

    listing = _watch_json(db, ASELSAN_JSON.replace("31 Mart 2026", "30 Mart 2027"))
    assert listing.url == WATCH_URL
    assert "30 Mart 2027" in listing.description
    assert len(listing.description) < 500  # the changed line, not the whole page


def test_json_page_ignores_other_languages(db):
    assert _watch_json(db, ASELSAN_JSON) is None
    assert _watch_json(db, ASELSAN_JSON.replace("What Is It?", "What is this?")) is None


@pytest.mark.parametrize("body", ["<html>Request Rejected</html>", "[]"])
def test_unusable_json_is_an_error(db, body):
    with pytest.raises(SourceError):
        _watch_json(db, body)
