"""Youthside (talentpickup.co) parsing tests - saved HTML fixtures only.

Fixture files were fetched once from talentpickup.co during milestone 6 and
refreshed against the redesigned Tailwind markup (no more <article class=
"job-card"> grid). No live network calls.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.sources.youthside import (
    YouthsideAdapter,
    parse_search_cards,
    parse_detail,
    page_company,
    parse_tr_date,
    is_country_level_location,
    _norm,
)
from internhunt.sources.pagewatcher import _page_hash
from internhunt.sources.base import HttpClient, Listing, SourceError

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


SEARCH_HTML = load_fixture("youthside_search.html")
DETAIL_HTML = load_fixture("youthside_detail.html")

DETAIL_URL = (
    "https://talentpickup.co/anadolu-isuzu/ilanlar/"
    "anadolu-isuzu-maliyet-muhasebe-proje-stajyeri-1"
)


# ------------------------------------------------------------- helpers


def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0,
        delay_max=0,
        sleep=lambda _s: None,
        transport=httpx.MockTransport(handler),
        max_attempts=1,
    )


# ------------------------------------------------------------- normalization


def test_norm_turkish():
    """NFKD normalization handles Turkish diacritics for stable hashing."""
    assert _norm("İstanbul") == "istanbul"
    assert _norm("Ankara") == "ankara"
    assert _norm("İzmir") == "izmir"


def test_pagehash_deterministic():
    """SHA-256 hash is deterministic for the same normalized text."""
    text = "Staj Programı at Anadolu Iszu in Bursa"
    assert _page_hash(text) == _page_hash(text)


def test_pagehash_differs_on_change():
    """Hash changes when text changes."""
    assert _page_hash("Staj Programı") != _page_hash("Mühendislik Stajı")


# ------------------------------------------------------------- dates


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("30 Aralık 2026", "2026-12-30"),
        ("15 Ekim 2026", "2026-10-15"),
        ("2026-12-31", "2026-12-31"),
        ("05.11.2026", "2026-11-05"),
        ("not a date", None),
        ("", None),
    ],
)
def test_parse_tr_date(raw, expected):
    assert parse_tr_date(raw) == expected


# ------------------------------------------------------------- country filter


@pytest.mark.parametrize(
    "location",
    ["", "   ", "TR", "tr", "Türkiye", "turkey", "DE"],
)
def test_is_country_level_location_true(location):
    assert is_country_level_location(location) is True


@pytest.mark.parametrize("location", ["Kocaeli", "İstanbul", "Bursa", "Kocaeli (Avr.)"])
def test_is_country_level_location_false(location):
    assert is_country_level_location(location) is False


# ------------------------------------------------------------- search page


def test_page_company_from_jsonld():
    assert page_company(SEARCH_HTML) == "Anadolu Isuzu"


def test_parse_search_cards_finds_all_six_cards():
    """The redesigned page exposes 6 server-rendered cards - parse them all."""
    cards = parse_search_cards(SEARCH_HTML)
    assert len(cards) == 6, f"expected 6 cards, got {len(cards)}"
    titles = [c["title"] for c in cards]
    assert any("Maliyet Muhasebe" in t for t in titles)
    assert any("Üretim Planlama" in t for t in titles)


def test_parse_search_cards_fields():
    cards = parse_search_cards(SEARCH_HTML, company="Anadolu Isuzu")
    card = next(c for c in cards if "Maliyet Muhasebe" in c["title"])
    assert card["company"] == "Anadolu Isuzu"
    assert card["location"] == "Kocaeli"
    assert card["deadline"] == "2026-12-31"
    assert card["employment_type"] == "Staj"
    assert card["url"].startswith("https://talentpickup.co/anadolu-isuzu/ilanlar/")
    assert card["description"], "snippet should not be empty"


def test_parse_search_cards_dedupes_urls():
    cards = parse_search_cards(SEARCH_HTML)
    urls = [c["url"] for c in cards]
    assert len(urls) == len(set(urls))


def test_parse_search_cards_empty():
    assert parse_search_cards("<html><body>No listings.</body></html>") == []
    assert parse_search_cards("") == []


def test_parse_search_cards_ignores_nav_links():
    """Bare /<slug>/ilanlar list links and other pages must not become cards."""
    html = """
    <html><body>
      <a href="https://talentpickup.co/anadolu-isuzu/ilanlar">Tüm İlanlar</a>
      <a href="https://talentpickup.co/anadolu-isuzu/hakkimizda">Hakkımızda</a>
    </body></html>
    """
    assert parse_search_cards(html) == []


# ------------------------------------------------------------- detail page


def test_parse_detail_required_fields():
    detail = parse_detail(DETAIL_HTML, page_url=DETAIL_URL)
    assert detail is not None
    assert "Maliyet Muhasebe" in detail["title"]
    assert detail["company"] == "Anadolu Isuzu"
    assert detail["location"] == "Kocaeli"
    assert detail["deadline"] == "2026-12-31"
    assert detail["employment_type"]
    assert detail["description"], "description must come from job-description div"
    # Never point apply_url at the login-gated redirect.
    assert detail["apply_url"] == DETAIL_URL


def test_parse_detail_no_title_returns_none():
    assert parse_detail("<html><body>maintenance page</body></html>", "https://x/") is None


def test_parse_detail_empty():
    assert parse_detail("", "https://x/") is None


def test_listing_structure():
    """Cards carry every key the adapter expects."""
    cards = parse_search_cards(SEARCH_HTML)
    for card in cards:
        for key in (
            "title",
            "company",
            "location",
            "url",
            "posted_date",
            "deadline",
            "employment_type",
            "description",
        ):
            assert key in card


# ------------------------------------------------------------- adapter


def test_adapter_requires_slugs():
    adapter = YouthsideAdapter(_make_http(lambda r: httpx.Response(200, text="")))
    with pytest.raises(SourceError, match="slugs"):
        adapter.search(["staj"], ["Kocaeli"])


def test_adapter_search_keeps_cards_without_keyword_match():
    """Single-company pages: keyword misses must NOT drop cards (logged only)."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/anadolu-isuzu/ilanlar"):
            return httpx.Response(200, text=SEARCH_HTML)
        if "/ilanlar/" in url:
            return httpx.Response(200, text=DETAIL_HTML)
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = YouthsideAdapter(
        _make_http(handler),
        log=lambda msg, level="info": logs.append((level, msg)),
        slugs=["anadolu-isuzu"],
    )
    # A keyword that matches NOTHING on the page: cards must still come back.
    listings = adapter.search(["quantum computing"], ["Kocaeli"])

    assert len(listings) == 6
    assert all(isinstance(item, Listing) for item in listings)
    assert all(item.location == "Kocaeli" for item in listings)
    # Raw card count is logged BEFORE filtering so redesigns are visible.
    raw_logs = [m for lvl, m in logs if "raw card(s) found before filtering" in m]
    assert any("6 raw card(s)" in m for m in raw_logs), logs


def test_adapter_search_filters_out_of_city_cards():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/anadolu-isuzu/ilanlar"):
            return httpx.Response(200, text=SEARCH_HTML)
        if "/ilanlar/" in url:
            return httpx.Response(200, text=DETAIL_HTML)
        return httpx.Response(404, text="not found")

    adapter = YouthsideAdapter(_make_http(handler), slugs=["anadolu-isuzu"])
    # All live cards are Kocaeli; Ankara matches none of them.
    assert adapter.search(["staj"], ["Ankara"]) == []


def test_adapter_search_zero_cards_raises_source_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>maintenance</body></html>")

    logs: list[tuple[str, str]] = []
    adapter = YouthsideAdapter(
        _make_http(handler),
        log=lambda msg, level="info": logs.append((level, msg)),
        slugs=["anadolu-isuzu"],
    )
    with pytest.raises(SourceError, match="0 job cards"):
        adapter.search(["staj"], ["Kocaeli"])
    # A clear warning explains that the page is server-rendered (not JS-only).
    assert any("page structure changed" in m for _lvl, m in logs)


def test_adapter_search_fetch_failure_is_isolated():
    """A failing slug must not crash the others."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "bad-slug" in url:
            return httpx.Response(404, text="not found")
        if url.endswith("/ilanlar"):
            return httpx.Response(200, text=SEARCH_HTML)
        if "/ilanlar/" in url:
            return httpx.Response(200, text=DETAIL_HTML)
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = YouthsideAdapter(
        _make_http(handler),
        log=lambda msg, level="info": logs.append((level, msg)),
        slugs=["bad-slug", "anadolu-isuzu"],
    )
    listings = adapter.search(["staj"], ["Kocaeli"])
    assert len(listings) == 6
    assert any("failed to fetch" in m for _lvl, m in logs)


def test_company_page_without_openings_is_not_a_failure():
    html = SEARCH_HTML.replace("/ilanlar/", "/x/")
    assert parse_search_cards(html) == [] and page_company(html)
    adapter = YouthsideAdapter(
        _make_http(lambda request: httpx.Response(200, text=html)), slugs=["anadolu-isuzu"]
    )
    assert adapter.search([], []) == []
    assert adapter.skip_expiry


def test_page_without_cards_or_company_still_fails():
    adapter = YouthsideAdapter(
        _make_http(lambda request: httpx.Response(200, text="<html></html>")), slugs=["x"]
    )
    with pytest.raises(SourceError):
        adapter.search([], [])
