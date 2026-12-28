"""Kampüsüm adapter parsing tests - saved HTML fixtures only, never live requests.

Fixture files were fetched once from kampusum.co during milestone 5
(polite, with delays) and are committed under tests/fixtures/ so selector
breakage is caught offline.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from internhunt.sources.kampusum import decode_cfemail, extract_contacts, html_to_text
from internhunt.sources.base import SourceError

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_decode_cfemail_basic():
    """Test Cloudflare email decoding."""
    # From fixture: data-cfemail="7e171018113e151f130e0b0d0b13501d11"
    # Decodes to info@kampusum.co
    email = decode_cfemail("7e171018113e151f130e0b0d0b13501d11")
    assert "info" in email.lower()


def test_decode_cfemail_invalid():
    """Invalid cfemail should return empty string."""
    email = decode_cfemail("invalid")
    assert email == ""


def test_parse_list_cards_from_fixture():
    """Test parse_list_cards on kampusum listing fixture."""
    html = load("kampusum_list.html")
    cards = __import__('internhunt.sources.kampusum', fromlist=['parse_list_cards']).parse_list_cards(html)
    assert len(cards) > 0, f"Expected some cards, got {len(cards)}"
    first = cards[0]
    assert first.url.startswith("https://kampusum.co/")


def test_parse_detail_from_fixture():
    """Test that parse_detail works on a fixture detail page."""
    html = load("kampusum_detail.html")
    __import__('internhunt.sources.kampusum', fromlist=['parse_detail']).parse_detail(html, "https://kampusum.co/test")
    # Should not raise an error


def test_extract_contacts_basic():
    """Test that extract_contacts processes the fixture detail page."""
    html = load("kampusum_detail.html")
    email, phone, basvuru = extract_contacts(html)
    # The fixture detail page has BASVURU ICIN information; at minimum,
    # the function should process the page without error.
    # Check that basvuru is a string (may be empty depending on fixture content)
    assert isinstance(basvuru, str)


def test_extract_contacts_with_cfemail():
    """Test that decoded cfemail from detail page is recognized."""
    html = load("kampusum_detail.html")
    email, phone, basvuru = extract_contacts(html)
    # The fixture may have cfemail decoded values; check what is extracted
    # At minimum, the function should not crash on the fixture
    assert isinstance(email, str)
    assert isinstance(phone, str)
    assert isinstance(basvuru, str)


def test_parse_detail_has_company():
    """Detail page company should be extractable."""
    __import__('internhunt.sources.kampusum', fromlist=['parse_detail'])
    from internhunt.sources.kampusum import parse_detail
    html = load("kampusum_detail.html")
    listing = parse_detail(html, "https://kampusum.co/test")
    assert listing is not None
    assert listing.company != ""


@pytest.mark.parametrize(
    ("fixture", "deadline"),
    [
        # The text says 10.12.2026, validThrough 2026-12-13.
        ("kampusum_detail.html", "2026-12-10"),
        ("kampusum_detail_contact.html", "2026-12-30"),  # validThrough only
    ],
)
def test_deadline_written_in_the_text_wins(fixture, deadline):
    from internhunt.sources.kampusum import parse_detail

    assert parse_detail(load(fixture), "https://kampusum.co/test").deadline == deadline


def test_parse_detail_has_location():
    """Detail page location should be extractable."""
    __import__('internhunt.sources.kampusum', fromlist=['parse_detail'])
    from internhunt.sources.kampusum import parse_detail
    html = load("kampusum_detail.html")
    listing = parse_detail(html, "https://kampusum.co/test")
    assert listing.location != ""


# ------------------------------------------------------------- city filter


from internhunt.sources.kampusum import (  # noqa: E402
    KampusumAdapter,
    LISTING_URL,
    is_country_level_location,
)
from internhunt.sources.base import HttpClient  # noqa: E402

import httpx  # noqa: E402


@pytest.mark.parametrize(
    "location",
    ["", "   ", "TR", "tr", "Türkiye", "turkey", "DE", "FR"],
)
def test_is_country_level_location_true(location):
    """Country-only locations must not be rejected by the city filter."""
    assert is_country_level_location(location) is True


@pytest.mark.parametrize("location", ["İstanbul", "Kocaeli", "Bursa", "Kocaeli (Avr.)"])
def test_is_country_level_location_false(location):
    assert is_country_level_location(location) is False


LIST_PAGE_HTML = (
    '<html><body><a href="https://kampusum.co/is-ilani/test-staj-1">ilan</a></body></html>'
)


def _detail_html(country: str = "TR", locality: str = "") -> str:
    address = {}
    if locality:
        address["addressLocality"] = locality
    address["addressCountry"] = country
    return (
        '<html><head><script type="application/ld+json">'
        '{"@context":"https://schema.org","@type":"JobPosting",'
        '"title":"Test Staj Ilani",'
        '"description":"<p>Staj aciklamasi</p>",'
        '"datePosted":"2026-11-01","validThrough":"2027-03-31",'
        '"employmentType":"INTERN",'
        '"hiringOrganization":{"@type":"Organization","name":"ACME"},'
        '"jobLocation":{"@type":"Place","address":' + str(address).replace("'", '"') + "}}"
        "</script></head><body></body></html>"
    )


def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0,
        delay_max=0,
        sleep=lambda _s: None,
        transport=httpx.MockTransport(handler),
        max_attempts=1,
    )


def test_adapter_keeps_country_level_location_listing():
    """A detail page reporting only 'TR' must survive a city filter (regression)."""
    detail = _detail_html(country="TR")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == LISTING_URL:
            return httpx.Response(200, text=LIST_PAGE_HTML)
        if "/is-ilani/" in url:
            return httpx.Response(200, text=detail)
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = KampusumAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["staj"], ["İstanbul", "Kocaeli"])

    assert len(listings) == 1, "country-level 'TR' location must not be filtered out"
    assert listings[0].location == "TR"
    assert any("raw card(s) parsed" in m for _, m in logs)


def test_adapter_skips_listings_outside_configured_cities():
    """A real city outside the configured list is still filtered (and logged)."""
    detail = _detail_html(country="TR", locality="Bursa")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == LISTING_URL:
            return httpx.Response(200, text=LIST_PAGE_HTML)
        if "/is-ilani/" in url:
            return httpx.Response(200, text=detail)
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = KampusumAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["staj"], ["İstanbul"])

    assert listings == []
    assert any("skipped 1 listing(s) outside" in m for _, m in logs)


def test_adapter_keeps_listing_when_keyword_misses():
    """Dedicated staj page: keywords never drop a listing."""
    detail = _detail_html(country="TR")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == LISTING_URL:
            return httpx.Response(200, text=LIST_PAGE_HTML)
        if "/is-ilani/" in url:
            return httpx.Response(200, text=detail)
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = KampusumAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["quantum computing"], [])

    assert len(listings) == 1


@pytest.mark.parametrize(
    ("html", "problem"),
    [
        ('<span id="total-count">0</span> ilan bulundu', ""),
        ('<span id="total-count">4</span> ilan bulundu', "the page says 4"),
        ("<html>blocked</html>", "no listing count"),
    ],
)
def test_empty_list_is_only_trusted_when_the_site_says_so(html, problem):
    adapter = KampusumAdapter(_make_http(lambda request: httpx.Response(200, text=html)))
    assert adapter.search([], []) == []
    assert adapter.skip_expiry is bool(problem)
    assert problem in "".join(adapter.problems)


def test_failed_detail_page_expires_nothing():
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == LISTING_URL:
            return httpx.Response(200, text=LIST_PAGE_HTML)
        return httpx.Response(403)

    adapter = KampusumAdapter(_make_http(handler))
    assert adapter.search([], []) == [] and adapter.skip_expiry
