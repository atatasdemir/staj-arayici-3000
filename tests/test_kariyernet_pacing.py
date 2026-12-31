"""Kariyer.net across runs: search budget + order, cooldown after a 403, detail skip.

MockTransport only, never live requests.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from internhunt.config import KariyerNetSettings
from internhunt.db import Database
from internhunt.relevance import RelevanceRules
from internhunt.scrape import upsert_listing
from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.kariyernet import MAX_DETAILS_PER_RUN, KariyerNetAdapter
from internhunt.sources.pacing import STATE_BLOCKED_UNTIL

KEYWORDS = ["makine", "otomotiv", "tasarım"]
CITIES = ["İstanbul", "Kocaeli"]  # 3 city ids -> 9 searches
NOW = datetime(2026, 12, 25, 9, 0, tzinfo=timezone.utc)
CARDS = (
    '<div data-test="ad-card"><a data-test="ad-card-item" href="/is-ilani/a-1">'
    '<span data-test="ad-card-title">Stajyer Makine Mühendisi</span></a></div>'
    '<div data-test="ad-card"><a data-test="ad-card-item" href="/is-ilani/b-2">'
    '<span data-test="ad-card-title">Üretim Stajyeri</span></a></div>'
)
EMPTY = "<p>Aramana uygun bir sonuç bulunamadı</p>"
DETAIL = (
    '<div data-test="qualifications-and-job-description">Makine mühendisliği</div>'
)


@pytest.fixture
def db(tmp_path) -> Database:
    database = Database(tmp_path / "t.db")
    database.init()
    return database


class Site:
    """Answers searches from `answers` (then `default`) and records every request."""

    def __init__(self, *answers: httpx.Response, default: str = CARDS, detail_status: int = 200):
        self.answers = list(answers)
        self.default = default
        self.detail_status = detail_status
        self.searches: list[tuple[str, str]] = []
        self.details: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/is-ilanlari":
            params = request.url.params
            self.searches.append((params["kw"], params.get("ct", "")))
            return self.answers.pop(0) if self.answers else httpx.Response(200, text=self.default)
        self.details.append(request.url.path)
        return httpx.Response(self.detail_status, text=DETAIL)


def make(db, site, *, budget=2, cooldown=20.0, now=NOW, searches=(), rules=None) -> KariyerNetAdapter:
    http = HttpClient(0, 0, sleep=lambda _s: None, transport=httpx.MockTransport(site))
    settings = KariyerNetSettings(
        max_searches_per_run=budget, cooldown_hours=cooldown, searches=searches
    )
    return KariyerNetAdapter(http, db=db, settings=settings, rules=rules, now=lambda: now)


def test_runs_cover_every_search_before_repeating_any(db):
    sent = []
    for day in range(3):
        site = Site()
        adapter = make(db, site, budget=3, now=NOW + timedelta(days=day))
        adapter.search(KEYWORDS, CITIES)
        assert len(site.searches) == 3
        assert adapter.skip_expiry is True
        sent += site.searches
    assert len(set(sent)) == 9


def test_budget_covering_every_search_allows_expiry(db):
    adapter = make(db, Site(), budget=9)
    adapter.search(KEYWORDS, CITIES)
    assert adapter.skip_expiry is False


@pytest.mark.parametrize("status", [403, 429])
def test_refusal_on_the_first_search_sends_nothing_more_and_starts_cooldown(db, status):
    site = Site(httpx.Response(status))
    with pytest.raises(SourceError, match=f"HTTP {status}"):
        make(db, site).search(KEYWORDS, CITIES)
    assert len(site.searches) == 1 and site.details == []
    until = datetime.fromisoformat(db.get_source_state("kariyernet", STATE_BLOCKED_UNTIL))
    assert until == NOW + timedelta(hours=20)

    during = Site()
    adapter = make(db, during, now=NOW + timedelta(hours=1))
    assert adapter.search(KEYWORDS, CITIES) == []
    assert during.searches == []
    assert adapter.skip_expiry is True
    assert "not contacting it until" in adapter.problems[0]

    after = Site()
    assert make(db, after, now=NOW + timedelta(hours=21)).search(KEYWORDS, CITIES)


def test_refusal_during_the_city_lookup_starts_cooldown(db):
    with pytest.raises(SourceError, match="HTTP 403"):
        make(db, Site(httpx.Response(403))).search(KEYWORDS, ["Bursa"])
    assert db.get_source_state("kariyernet", STATE_BLOCKED_UNTIL)


def test_later_refusal_keeps_earlier_results_without_details(db):
    site = Site(httpx.Response(200, text=CARDS), httpx.Response(403))
    adapter = make(db, site, budget=9)
    listings = adapter.search(KEYWORDS, CITIES)
    assert len(site.searches) == 2 and site.details == []
    assert len(listings) == 2
    assert adapter.skip_expiry is True
    assert "refusal" in adapter.problems[0]


def test_refused_detail_page_stops_the_other_details(db):
    site = Site(detail_status=403)
    assert len(make(db, site).search(KEYWORDS, CITIES)) == 2
    assert len(site.details) == 1
    assert db.get_source_state("kariyernet", STATE_BLOCKED_UNTIL)


def test_other_errors_do_not_start_a_cooldown(db):
    with pytest.raises(SourceError, match="HTTP 404"):
        make(db, Site(httpx.Response(404))).search(KEYWORDS, CITIES)
    assert db.get_source_state("kariyernet", STATE_BLOCKED_UNTIL) is None


def test_known_postings_get_no_detail_request(db):
    for item in make(db, Site()).search(KEYWORDS, CITIES):
        upsert_listing(db, item, "kariyernet")
    again = Site()
    for item in make(db, again).search(KEYWORDS, CITIES):
        upsert_listing(db, item, "kariyernet")
    assert again.details == []
    assert all(row["description"] == "Makine mühendisliği" for row in db.list_listings())


def test_few_searches_may_honestly_find_nothing(db):
    assert make(db, Site(default=EMPTY)).search(KEYWORDS, CITIES) == []


def test_page_without_cards_or_empty_state_is_an_error(db):
    with pytest.raises(SourceError, match="0 results"):
        make(db, Site(default="<html></html>")).search(KEYWORDS, CITIES)


@pytest.mark.parametrize(("deadline", "requests"), [("2026-12-24", 1), ("2026-12-25", 0), (None, 0)])
def test_detail_is_read_again_once_the_deadline_has_passed(db, deadline, requests):
    for item in make(db, Site()).search(KEYWORDS, CITIES):
        item.deadline = deadline if item.url.endswith("a-1") else None
        upsert_listing(db, item, "kariyernet")
    again = Site()
    make(db, again).search(KEYWORDS, CITIES)
    assert len(again.details) == requests


def _cards(*titles: str) -> str:
    return "".join(
        f'<div data-test="ad-card"><a data-test="ad-card-item" href="/is-ilani/{number}">'
        f'<span data-test="ad-card-title">{title}</span></a></div>'
        for number, title in enumerate(titles)
    )


def test_only_a_few_job_pages_are_opened_best_titles_first(db):
    titles = ["Stajyer"] * 20 + ["Pazarlama Stajyeri", "Makine Mühendisliği Stajyeri"]
    page = _cards(*titles)
    opened = []
    for _ in range(2):
        site = Site(default=page)
        found = make(db, site, rules=RelevanceRules()).search(KEYWORDS, CITIES)
        assert len(found) == len(titles)  # the others are stored from their card
        assert len(site.details) == MAX_DETAILS_PER_RUN
        opened += site.details
        for item in found:
            item.company = item.url  # one row each
            upsert_listing(db, item, "kariyernet")
    assert opened[0] == "/is-ilani/21"
    assert len(set(opened)) == 2 * MAX_DETAILS_PER_RUN  # the next run opens other pages
    assert "/is-ilani/20" not in opened  # no description could make this one relevant


def test_own_search_list_replaces_keywords_and_cities(db):
    searches = (("stajyer", "İstanbul"), ("yaz stajı", "Kocaeli"))
    site = Site()
    adapter = make(db, site, budget=9, searches=searches)
    adapter.search(KEYWORDS, CITIES)
    assert sorted(site.searches) == [("stajyer", "34"), ("stajyer", "82"), ("yaz stajı", "41")]
    assert adapter.skip_expiry is False


def test_searches_for_a_city_without_an_id_are_reported(db):
    site = Site()
    adapter = make(db, site, budget=9, searches=(("staj", "Atlantis"), ("staj", "Kocaeli")))
    adapter.search(KEYWORDS, CITIES)
    assert "Atlantis" in adapter.problems[0]
    assert site.searches[1:] == [("staj", "41")]  # after one lookup of the unknown city
