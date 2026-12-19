"""LinkedIn pacing across runs: query budget + rotation, cooldown, known-detail skip.

MockTransport only, never live requests. Uses a real temp Database for the
cross-run state (source_state table).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from internhunt.config import LinkedInSettings
from internhunt.db import Database
from internhunt.scrape import upsert_listing
from internhunt.sources.base import HttpClient
from internhunt.sources.linkedin import STATE_BLOCKED_UNTIL, STATE_NEXT_QUERY, LinkedInAdapter

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH_HTML = (FIXTURES / "linkedin_search.html").read_text(encoding="utf-8")
DETAIL_HTML = (FIXTURES / "linkedin_detail.html").read_text(encoding="utf-8")

KEYWORDS = ["staj", "intern", "stajyer"]
CITIES = ["İstanbul", "Tekirdağ"]  # 6 queries
NOW = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path) -> Database:
    database = Database(tmp_path / "t.db")
    database.init()
    return database


class Recorder:
    def __init__(self, search_answers=(), missing_detail=""):
        self.answers = list(search_answers)
        self.missing_detail = missing_detail
        self.searches: list[tuple[str, str]] = []
        self.details: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/jobs/search":
            self.searches.append(
                (request.url.params.get("keywords"), request.url.params.get("location"))
            )
            if self.answers:
                return self.answers.pop(0)
            return httpx.Response(200, text=SEARCH_HTML)
        self.details.append(str(request.url))
        if self.missing_detail and self.missing_detail in str(request.url):
            return httpx.Response(404)
        return httpx.Response(200, text=DETAIL_HTML)


def make(db, recorder, *, budget=2, cooldown=6.0, now=NOW, logs=None):
    http = HttpClient(0, 0, sleep=lambda _s: None, transport=httpx.MockTransport(recorder))
    settings = LinkedInSettings(
        max_searches_per_run=budget, search_delay_min=0, search_delay_max=0, cooldown_hours=cooldown
    )
    log = (lambda msg, level="info": logs.append((level, msg))) if logs is not None else None
    return LinkedInAdapter(http, log=log, db=db, settings=settings, now=lambda: now)


def test_budget_limits_queries_and_rotation_continues_next_run(db):
    first = Recorder()
    adapter = make(db, first, budget=4)
    adapter.search(KEYWORDS, CITIES)
    assert len(first.searches) == 4
    assert adapter.skip_expiry is True  # not every query ran this time
    assert db.get_source_state("linkedin", STATE_NEXT_QUERY) == "4"

    second = Recorder()
    make(db, second, budget=4).search(KEYWORDS, CITIES)
    # Queries 5 and 6, then wraps around to 1 and 2.
    assert [kw for kw, _ in second.searches] == ["stajyer", "stajyer", "staj", "staj"]
    assert db.get_source_state("linkedin", STATE_NEXT_QUERY) == "2"


def test_budget_covering_every_query_allows_expiry(db):
    recorder = Recorder()
    adapter = make(db, recorder, budget=10)
    adapter.search(KEYWORDS, CITIES)
    assert len(recorder.searches) == 6
    assert adapter.skip_expiry is False


def test_429_starts_cooldown_and_next_run_resumes_at_the_blocked_query(db):
    logs: list = []
    recorder = Recorder([httpx.Response(200, text=SEARCH_HTML), httpx.Response(429)])
    listings = make(db, recorder, budget=6, logs=logs).search(KEYWORDS, CITIES)

    assert len(recorder.searches) == 2
    assert listings  # cards from the first query are kept
    assert db.get_source_state("linkedin", STATE_NEXT_QUERY) == "1"  # retry the blocked one first
    until = datetime.fromisoformat(db.get_source_state("linkedin", STATE_BLOCKED_UNTIL))
    assert until == NOW + timedelta(hours=6)
    assert any("cooldown" in msg for level, msg in logs if level == "warning")


def test_run_inside_cooldown_sends_nothing_and_skips_expiry(db):
    db.set_source_state(
        "linkedin", STATE_BLOCKED_UNTIL, (NOW + timedelta(hours=1)).isoformat()
    )
    logs: list = []
    recorder = Recorder()
    adapter = make(db, recorder, logs=logs)
    assert adapter.search(KEYWORDS, CITIES) == []
    assert recorder.searches == [] and recorder.details == []
    assert adapter.skip_expiry is True
    assert any("cooldown" in msg for _, msg in logs)


def test_run_after_cooldown_searches_again(db):
    db.set_source_state(
        "linkedin", STATE_BLOCKED_UNTIL, (NOW - timedelta(minutes=1)).isoformat()
    )
    recorder = Recorder()
    make(db, recorder, budget=1).search(KEYWORDS, CITIES)
    assert len(recorder.searches) == 1


def test_zero_cooldown_hours_disables_cooldown(db):
    recorder = Recorder([httpx.Response(200, text=SEARCH_HTML), httpx.Response(429)])
    make(db, recorder, budget=6, cooldown=0).search(KEYWORDS, CITIES)
    assert db.get_source_state("linkedin", STATE_BLOCKED_UNTIL) is None


def test_known_postings_get_no_detail_fetch(db):
    # The Akçansa detail page fails, so only the Magnum posting gets a description.
    first = Recorder(missing_detail="4491389232")
    for item in make(db, first, budget=1).search(KEYWORDS, CITIES):
        upsert_listing(db, item, "linkedin")
    assert len(first.details) == 2

    logs: list = []
    second = Recorder()
    listings = make(db, second, budget=1, logs=logs).search(KEYWORDS, CITIES)
    # Only the posting stored without a description is fetched again.
    assert len(second.details) == 1 and "4491389232" in second.details[0]
    assert len(listings) == 2
    assert any("1 card(s) already stored with a description" in msg for _, msg in logs)
    # The stored description survives the card-only refresh.
    for item in listings:
        upsert_listing(db, item, "linkedin")
    magnum = [row for row in db.list_listings() if "Magnum" in row["company"]]
    assert magnum and all(row["description"] for row in magnum)


def test_without_db_every_query_is_sent(db):
    recorder = Recorder()
    http = HttpClient(0, 0, sleep=lambda _s: None, transport=httpx.MockTransport(recorder))
    LinkedInAdapter(http, search_delay=(0, 0)).search(KEYWORDS, CITIES)
    assert len(recorder.searches) == 6


def test_settings_delay_is_used_between_searches(db):
    pauses: list[float] = []
    recorder = Recorder()
    http = HttpClient(0, 0, sleep=pauses.append, transport=httpx.MockTransport(recorder))
    settings = LinkedInSettings(max_searches_per_run=3, search_delay_min=9, search_delay_max=9)
    LinkedInAdapter(http, db=db, settings=settings, now=lambda: NOW).search(KEYWORDS, CITIES)
    assert pauses.count(9) == 2  # before the 2nd and 3rd searches
