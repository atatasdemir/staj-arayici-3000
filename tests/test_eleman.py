"""Eleman.net adapter parsing tests - saved HTML fixtures only, never live requests.

Fixture files were fetched once from eleman.net during milestone 5
(polite, with delays) and are committed under tests/fixtures/ so selector
breakage is caught offline. The adapter tests use httpx.MockTransport with
crafted list/detail pages - no network.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from internhunt.db import Database
from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.eleman import (
    ElemanAdapter,
    _parse_title_fields,
    build_search_url,
    has_internship_signal,
    location_matches_cities,
    parse_cards,
    parse_detail,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ------------------------------------------------------------------ parsing

def test_parse_cards_from_fixture():
    """Test parse_cards on eleman listing fixture."""
    html = load("eleman_list.html")
    cards = parse_cards(html)
    assert len(cards) > 0, f"Expected some cards, got {len(cards)}"
    first = cards[0]
    assert first.url.startswith("https://www.eleman.net/")


def test_parse_cards_extracts_title_location_snippet():
    """List cards carry title/location/snippet used by the pre-filters."""
    html = load("eleman_list.html")
    cards = parse_cards(html)
    with_fields = [c for c in cards if c.title and c.location]
    assert len(with_fields) > 10, "list markup changed: title/location not parsed"
    # Locations are city - district strings (fixture: TEDİ in Bayrampaşa).
    assert any("İstanbul" in c.location for c in cards)
    assert all(c.url.startswith("https://www.eleman.net/is-ilani/") for c in cards)


def test_parse_cards_falls_back_to_links_without_chunks():
    """No ilan_id chunks -> bare link scanning still returns cards."""
    html = '<a href="https://www.eleman.net/is-ilani/foo-i1">x</a>'
    cards = parse_cards(html)
    assert len(cards) == 1
    assert cards[0].url == "https://www.eleman.net/is-ilani/foo-i1"
    assert cards[0].title == ""


# --------------------------------------------------------------- search URL

def test_build_search_url_is_get_query_form():
    """The GET form (?aranan=...&arandi=e) is the only form that really filters.

    The old path form /is-ilanlari/<city>-<query> silently fell back to the
    unfiltered generic listing (the irrelevant-job flood), so the URL must
    stay on the GET form with no path slug.
    """
    url = build_search_url("stajyer muhendis")
    base, _, query_string = url.partition("?")
    assert base == "https://www.eleman.net/is-ilanlari"
    assert "aranan=stajyer+muhendis" in query_string
    assert "arandi=e" in query_string


def test_build_search_url_encodes_turkish_query():
    url = build_search_url("makine mühendisliği stajı")
    assert url.startswith("https://www.eleman.net/is-ilanlari?")
    assert "aranan=makine+m%C3%BChendisli%C4%9Fi+staj%C4%B1" in url


def test_build_search_url_defaults_when_empty():
    url = build_search_url("   ")
    assert "aranan=stajyer+m%C3%BChendis" in url


# ----------------------------------------------------------------- filters

def test_internship_signal_matrix():
    # Signals in title / employment_type / description all count.
    assert has_internship_signal("Stajyer Mühendis")
    assert has_internship_signal("", "Staj", "")
    assert has_internship_signal("", "", "Bu ilan için staj deneyimi aranıyor")
    assert has_internship_signal("Aday Mühendis")
    assert has_internship_signal("long-term intern")
    assert has_internship_signal("uzun dönem stajyer")
    # The full-time flood (cleaning, security, waiter, ...) must NOT pass.
    assert not has_internship_signal("Temizlik Görevlisi", "Tam Zamanlı", "Görev tanımı")
    assert not has_internship_signal("Garson", "", "")
    assert not has_internship_signal("Ön Muhasebe Elemanı", "", "")
    assert not has_internship_signal("")


def test_location_matches_cities_matrix():
    cities = ["İstanbul", "Kocaeli"]
    # Configured cities match in Turkish and ASCII spelling ...
    assert location_matches_cities("İstanbul Avrupa - Bayrampaşa", cities)
    assert location_matches_cities("Kocaeli - Gebze", cities)
    assert location_matches_cities("Istanbul", cities)
    # ... empty / country-level cannot disprove the cities ...
    assert location_matches_cities("", cities)
    assert location_matches_cities("Türkiye", cities)
    # ... any other city is rejected (the flood came from all over TR).
    assert not location_matches_cities("Ankara - Yenimahalle", cities)
    assert not location_matches_cities("Diyarbakır", cities)
    assert not location_matches_cities("Muğla - Fethiye", cities)
    assert not location_matches_cities("İzmir - Bornova", cities)
    # No cities configured -> nothing to enforce.
    assert location_matches_cities("Ankara", [])


def test_parse_title_fields_city_is_not_title_garbage():
    """City/company are located via the 'İlan No' marker, never by fixed index."""
    title, company, location = _parse_title_fields(
        "Güvenlik Elemanı - Sabit Vardiya Aranıyor - Ankara - X Güvenlik Ltd "
        "- İlan No : 123 | Eleman.net"
    )
    assert title == "Güvenlik Elemanı"
    assert location == "Ankara"
    assert company == "X Güvenlik Ltd"

    # Without the structured suffix nothing is invented.
    _t, company, location = _parse_title_fields("Ön Muhasebe Aranıyor | Eleman.net")
    assert location == ""
    assert company == ""


# ------------------------------------------------------------------ detail

def test_parse_detail_from_fixture():
    """Test that parse_detail works on a fixture detail page."""
    html = load("eleman_detail.html")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert listing is not None
    assert listing.title != ""


def test_parse_detail_has_company():
    """Detail page company should be extractable."""
    html = load("eleman_detail.html")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert listing.company != ""


def test_parse_detail_has_location():
    """Detail page location should be extractable (JSON-LD jobLocation)."""
    html = load("eleman_detail.html")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert listing.location != ""
    assert "Kocaeli" in listing.location


def test_parse_detail_has_posted_date():
    """Detail page posted_date should be extractable."""
    html = load("eleman_detail.html")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert listing.posted_date is not None


def test_adapter_key_fields():
    """Test that parse_cards returns Cards with expected fields."""
    html = load("eleman_list.html")
    cards = parse_cards(html)
    for c in cards:
        assert hasattr(c, "url")


# --------------------------------------------------------- adapter filtering

def _list_card_html(card_id: int, slug: str, title: str, location: str, snippet: str) -> str:
    url = f"https://www.eleman.net/is-ilani/{slug}-i{card_id}"
    return (
        f'<div class="c-box__body ilan_listeleme_bol " id="ilan_id_{card_id}">'
        f'<a href="{url}" title="{title} iş ilanı" target="_blank">'
        f'<h3 class="c-showcase-box__title u-gap-bottom-xsmall">{title}</h3>'
        f'<div class="l-flex">'
        f'<span class="c-showcase-box__subtitle">'
        f'<i class="hgi hgi-stroke hgi-rounded hgi-corporate"></i> ACME <br> '
        f'<i class="hgi hgi-stroke hgi-rounded hgi-location-01"></i> {location}</span>'
        f'<span class="c-showcase-box__text">{snippet}</span>'
        f"</div></a></div>"
    )


LIST_HTML = "<html><body>" + "".join(
    [
        _list_card_html(1, "stajyer-muhendis", "Stajyer Mühendis", "Kocaeli - Gebze",
                        "Stajyer mühendis aranıyor, staj programı"),
        _list_card_html(2, "temizlik-gorevlisi", "Temizlik Görevlisi", "Ankara - Çankaya",
                        "Tam zamanlı temizlik görevlisi alınacaktır."),
        _list_card_html(3, "stajyer-urun-gelistirme", "Stajyer Ürün Geliştirme", "Bursa - Nilüfer",
                        "Stajyer ürün geliştirme elemanı"),
        _list_card_html(4, "eleman-alimi", "Eleman Alımı", "Kocaeli - Gebze",
                        "Stajyer alımı yapılacaktır"),
    ]
) + "</body></html>"

DETAIL_KEEP_HTML = (
    "<html><head><title>Stajyer Mühendis - Kocaeli - ACME A.Ş. - İlan No : 1 "
    "| Eleman.net</title></head><body></body></html>"
)
# Pre-filter passes (snippet signal + Kocaeli) but the parsed listing itself
# carries no internship signal anywhere -> the post-filter must drop it.
DETAIL_DROP_HTML = (
    "<html><head><title>Depo Sorumlusu - Kocaeli - X Ltd - İlan No : 4 "
    "| Eleman.net</title></head><body></body></html>"
)


def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0,
        delay_max=0,
        sleep=lambda _s: None,
        transport=httpx.MockTransport(handler),
        max_attempts=2,
    )


def test_adapter_filters_fulltime_and_out_of_city():
    """Only in-city internships survive; irrelevant detail pages never fetched."""
    search_urls: list[str] = []
    detail_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "aranan=" in url:
            search_urls.append(url)
            return httpx.Response(200, text=LIST_HTML)
        detail_urls.append(url)
        if url.endswith("-i1"):
            return httpx.Response(200, text=DETAIL_KEEP_HTML)
        if url.endswith("-i4"):
            return httpx.Response(200, text=DETAIL_DROP_HTML)
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = ElemanAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["stajyer muhendis"], ["İstanbul", "Kocaeli"])

    # Search used the GET query form (never the path form that fell back to
    # the unfiltered generic listing).
    assert len(search_urls) == 1
    assert search_urls[0].startswith("https://www.eleman.net/is-ilanlari?")
    assert search_urls[0].split("?")[0] == "https://www.eleman.net/is-ilanlari"

    # Only the clean Kocaeli internship is kept.
    assert [item.title for item in listings] == ["Stajyer Mühendis"]
    assert listings[0].location and "Kocaeli" in listings[0].location

    # Pre-filter: full-time (i2) and out-of-city (i3) details never fetched.
    assert not any(url.endswith("-i2") for url in detail_urls)
    assert not any(url.endswith("-i3") for url in detail_urls)
    # Post-filter: i4 passed the card pre-filter but its parsed listing has
    # no internship signal -> dropped after the detail fetch.
    assert any(url.endswith("-i4") for url in detail_urls)

    # Raw count is logged before filtering, and both drop reasons are logged.
    assert any("raw card(s) before filtering" in m for _, m in logs)
    assert any("non-internship listing(s)" in m for _, m in logs)
    assert any("outside the configured cities" in m for _, m in logs)


def test_adapter_all_filtered_returns_empty_with_warning():
    """Every card filtered out -> empty list + warning (never an exception)."""
    only_fulltime = (
        "<html><body>"
        + _list_card_html(9, "komi", "Komi", "Ankara - Çankaya", "Tam zamanlı komi")
        + "</body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=only_fulltime)

    logs: list[tuple[str, str]] = []
    adapter = ElemanAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["stajyer muhendis"], ["İstanbul", "Kocaeli"])
    assert listings == []
    assert any("0 listings after filtering" in m for _, m in logs)


# ------------------------------- "intern" is a whole word, not a substring


@pytest.mark.parametrize("title", ["International Sales Manager", "Internal Audit Specialist"])
def test_intern_substring_is_not_an_internship_signal(title):
    from internhunt.sources.eleman import has_internship_signal

    assert not has_internship_signal(title)


@pytest.mark.parametrize("title", ["Intern", "Internship"])
def test_intern_word_is_an_internship_signal(title):
    from internhunt.sources.eleman import has_internship_signal

    assert has_internship_signal(title)


def test_unreachable_site_fails_the_source():
    adapter = ElemanAdapter(_make_http(lambda request: httpx.Response(404)))
    with pytest.raises(SourceError, match="every search failed"):
        adapter.search(["staj"], ["İstanbul"])


NOW = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path) -> Database:
    database = Database(tmp_path / "t.db")
    database.init()
    return database


@pytest.mark.parametrize("status", [403, 429])
def test_first_refusal_ends_the_run_and_starts_a_cooldown(db, status):
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status)

    def run(now):
        adapter = ElemanAdapter(_make_http(handler), db=db, now=lambda: now)
        return adapter, adapter.search(["staj", "stajyer"], ["Kocaeli"])

    with pytest.raises(SourceError, match=f"refused the app - HTTP {status}"):
        run(NOW)
    assert len(requests) == 1

    adapter, listings = run(NOW + timedelta(hours=19))
    assert (listings, adapter.skip_expiry, len(requests)) == ([], True, 1)
    assert "not contacting it until" in adapter.problems[0]

    with pytest.raises(SourceError):
        run(NOW + timedelta(hours=21))
    assert len(requests) == 2


def test_refusal_on_a_later_page_keeps_what_was_found(db):
    cards = "".join(
        _list_card_html(n, f"stajyer-{n}", f"Stajyer Mühendis {n}", "Kocaeli - Gebze", "staj")
        for n in (1, 2, 3)
    )
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if "/is-ilani/" not in requests[-1]:
            return httpx.Response(200, text=cards)
        first = sum("/is-ilani/" in url for url in requests) == 1
        return httpx.Response(200, text=DETAIL_KEEP_HTML) if first else httpx.Response(403)

    adapter = ElemanAdapter(_make_http(handler), db=db, now=lambda: NOW)
    assert len(adapter.search(["staj", "stajyer"], ["Kocaeli"])) == 1
    assert len(requests) == 3  # one search, two details, then nothing more
    assert adapter.skip_expiry and "earlier results kept" in adapter.problems[0]


def test_one_failed_search_is_reported_and_expires_nothing():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(404 if len(calls) == 1 else 200, text="")

    adapter = ElemanAdapter(_make_http(handler))
    assert adapter.search(["staj"], ["İstanbul"]) == []
    assert adapter.skip_expiry and "1 of 2 searches failed" in adapter.problems[0]


@pytest.mark.parametrize("break_jsonld", [False, True])
def test_description_is_the_full_text_even_without_usable_jsonld(break_jsonld):
    html = load("eleman_detail.html")
    if break_jsonld:
        html = html.replace("application/ld+json", "text/plain")
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert len(listing.description) > 1000
    assert "<" not in listing.description


def test_line_break_inside_jsonld_text_is_accepted():
    html = '<script type="application/ld+json">{"@type": "JobPosting", "title": "Stajyer", ' \
        '"description": "bir\niki", "datePosted": "2026-12-01"}</script>'
    listing = parse_detail(html, "https://www.eleman.net/test")
    assert (listing.description, listing.posted_date) == ("bir\niki", "2026-12-01")
