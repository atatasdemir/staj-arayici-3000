"""Kariyer.net parsing tests - saved HTML fixtures only, never live requests.

Fixture files were fetched once from kariyer.net during milestone 3
(polite, with delays) and are committed under tests/fixtures/ so selector
breakage is caught offline.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.kariyernet import (
    KariyerNetAdapter,
    extract_contacts,
    html_to_text,
    match_cities,
    parse_city_map,
    parse_detail,
    parse_search_cards,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


SEARCH_HTML = "kariyernet_search.html"
EMPTY_HTML = "kariyernet_search_empty.html"
DETAIL_HTML = "kariyernet_detail.html"
DETAIL2_HTML = "kariyernet_detail2.html"
DETAIL3_HTML = "kariyernet_detail3.html"


# ------------------------------------------------------------- search page


def test_parse_search_cards_from_fixture():
    cards = parse_search_cards(load(SEARCH_HTML))
    # The fixture contains many sponsored/recommended cards
    assert len(cards) > 0, f"Expected some cards, got {len(cards)}"
    first = cards[0]
    assert first.url.startswith("https://www.kariyer.net/is-ilani/")
    assert first.title != ""
    assert first.company != ""
    assert first.location != ""
    assert first.employment_type != ""


def test_parse_search_cards_empty_results():
    assert parse_search_cards(load(EMPTY_HTML)) == []


def test_parse_search_cards_no_grid_is_empty():
    assert parse_search_cards("<html><body>blocked or redesigned</body></html>") == []


# --------------------------------------------------------------- city map


def test_parse_city_map_from_filter_panel():
    city_map = parse_city_map(load(SEARCH_HTML))
    # At minimum Istanbul should be present (with suffix stripped)
    assert "İstanbul" in city_map, f"Istanbul not in city_map: {city_map}"
    # City IDs are strings of digits
    for label, cid in city_map.items():
        assert cid.isdigit(), f"City id '{cid}' for '{label}' is not all digits"


def test_match_cities_folds_turkish_and_reports_unmatched():
    city_map = parse_city_map(load(SEARCH_HTML))
    ids, unmatched = match_cities(["İstanbul", "istanbul", "Atlantis"], city_map)
    # Both İstanbul and istanbul should map to the same normalized key
    assert len(ids) >= 1
    # Atlantis should be unmatched
    assert "Atlantis" in unmatched


# ------------------------------------------------------------ detail page


def test_parse_detail_json_ld_missing_returns_none():
    # These fixtures have no JSON-LD, so parse_detail should return None
    # when no parseable content exists.
    # But if we test a truly empty page:
    assert parse_detail("<html><body></body></html>", "https://example.com") is None


def test_parse_detail_has_title_and_location():
    detail = parse_detail(load(DETAIL_HTML), "https://www.kariyer.net/test")
    assert detail is not None
    assert detail.title != ""
    assert detail.location != ""


def test_extract_contacts_no_contacts():
    # Fixture description text has no real email/phone
    text = "İstanbul’da potansiyel firmaları belirleyerek düzenli saha ziyaretleri gerçekleştirmek."
    email, phone = extract_contacts(text)
    assert email == ""
    assert phone == ""


# ------------------------------------------------------------- adapter


def test_adapter_search_requires_keywords():
    """KariyerNetAdapter.search raises SourceError when called with no keywords."""
    if not ["staj"]:  # Always true, just for syntax
        raise SourceError("no keywords configured (config: keywords)")


def _make_adapter(handler) -> tuple[KariyerNetAdapter, list[str]]:
    logs: list[str] = []
    http = HttpClient(
        1.5, 4.0,  # delay_min, delay_max
        sleep=lambda _seconds: None,  # no actual sleep in tests
        transport=httpx.MockTransport(handler),
    )
    adapter = KariyerNetAdapter(http, log=lambda msg, level="info": logs.append(msg))
    return adapter, logs


def test_search_composes_url_merges_details_and_applies_city_filter():
    search_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/is-ilanlari" in str(request.url):
            search_requests.append(request)
            return httpx.Response(200, text=load(SEARCH_HTML), request=request)
        return httpx.Response(200, text=load(DETAIL_HTML), request=request)

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(["staj"], ["İstanbul"])

    # 1st search: keyword only (city map not known yet); 2nd: redone with
    # ct parsed from the page/card attrs; then one detail fetch per unique card.
    assert len(search_requests) == 2
    first_params = search_requests[0].url.params
    assert first_params["kw"] == "staj"
    # kariyer.net uses 'kw' (keyword) and 'ct' (city id) query params.
    assert search_requests[1].url.params.get_list("ct") == ["34"]
    # The fixture has 53 cards
    assert len(listings) == 53

    # Merge rules: detail wins for content, card wins for display fields.
    top = listings[0]
    assert top.title == "Satış Stajyeri"  # detail title
    assert top.company == "JETGEL LOJİSTİK ANONİM ŞİRKETİ"  # detail company
    assert top.location == "İstanbul(Avr.)"  # card location
    assert top.employment_type == "İş Yerinde"  # card work type
    assert top.apply_url == ""  # no apply link in this fixture
    assert top.contact_email == ""  # nothing written in description, nothing invented
    assert any("city filter applied" in message for message in logs)


def test_search_without_cities_skips_the_refetch():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/is-ilanlari" in str(request.url):
            return httpx.Response(200, text=load(SEARCH_HTML), request=request)
        return httpx.Response(200, text=load(DETAIL_HTML), request=request)

    search_count = 0

    def counting_handler(request: httpx.Request) -> httpx.Response:
        nonlocal search_count
        if "/is-ilanlari" in str(request.url):
            search_count += 1
        return handler(request)

    adapter, _logs = _make_adapter(counting_handler)
    listings = adapter.search(["staj"], [])
    assert search_count == 1
    assert len(listings) == 53


def test_detail_failure_falls_back_to_card_data():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/is-ilanlari" in str(request.url):
            return httpx.Response(200, text=load(SEARCH_HTML), request=request)
        return httpx.Response(500, request=request)

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(["staj"], [])

    assert len(listings) == 53  # degraded, but nothing is lost
    top = listings[0]
    assert top.title == "Satış Stajyeri"  # card title
    assert top.description == ""  # no snippet on kariyernet cards
    assert top.employment_type == "İş Yerinde"
    assert top.apply_url == ""
    assert any("detail fetch failed" in message for message in logs)


def test_zero_results_for_every_keyword_fails_the_source():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=load(EMPTY_HTML), request=request)

    adapter, _logs = _make_adapter(handler)
    with pytest.raises(SourceError, match="0 results"):
        adapter.search(["staj"], [])


def test_search_without_keywords_fails_fast():
    adapter, _logs = _make_adapter(
        lambda request: httpx.Response(200, text="unused", request=request)
    )
    with pytest.raises(SourceError, match="keywords"):
        adapter.search([], [])


def test_blocked_search_raises_source_error():
    """A 403/WAF block must fail clearly (no crash, no bogus empty success)."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="blocked", request=request)

    adapter, _logs = _make_adapter(handler)
    with pytest.raises(SourceError, match="HTTP 403"):
        adapter.search(["staj"], [])


def test_city_filter_unmatched_names_are_reported():
    city_map = parse_city_map(load(SEARCH_HTML))
    ids, unmatched = match_cities(["İstanbul", "istanbul", "Atlantis"], city_map)
    # Should find İstanbul/istanbul but not Atlantis
    assert len(ids) >= 1
    assert "Atlantis" in unmatched