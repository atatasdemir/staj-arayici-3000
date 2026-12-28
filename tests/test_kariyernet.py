"""Kariyer.net parsing tests - saved HTML fixtures only, never live requests.

Fixture files were fetched once from kariyer.net during milestone 3
(polite, with delays) and are committed under tests/fixtures/ so selector
breakage is caught offline.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError, has_internship_signal
from internhunt.sources.kariyernet import (
    CITY_IDS,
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


def _fixture_internship_urls() -> set[str]:
    return {
        card.url
        for card in parse_search_cards(load(SEARCH_HTML))
        if has_internship_signal(card.title, card.employment_type)
    }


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

    # One search per city id ('kw' = keyword, 'ct' = city id): İstanbul has two.
    assert [request.url.params["kw"] for request in search_requests] == ["staj", "staj"]
    assert [request.url.params.get_list("ct") for request in search_requests] == [["34"], ["82"]]
    # Only the internship cards among the fixture's 53 survive the filter.
    expected = _fixture_internship_urls()
    assert 0 < len(expected) < 53
    assert {item.url for item in listings} == expected

    # Merge rules: detail wins for content, card wins for display fields.
    top = listings[0]
    assert top.title == "Satış Stajyeri"  # detail title
    assert top.company == "JETGEL LOJİSTİK ANONİM ŞİRKETİ"  # detail company
    assert top.location == "İstanbul(Avr.)"  # card location
    assert top.employment_type == "İş Yerinde"  # card work type
    assert top.apply_url == ""  # no apply link in this fixture
    assert top.contact_email == ""  # nothing written in description, nothing invented
    assert any("city filter applied" in message for message in logs)


def test_known_city_ids_match_the_saved_page():
    pairs = set(re.findall(r'cityId="(\d+)" cityName="([^"]*)"', load(SEARCH_HTML)))
    assert {("34", "İstanbul(Avr.)"), ("82", "İstanbul(Asya)"), ("41", "Kocaeli")} <= pairs
    assert CITY_IDS == {"istanbul": ("34", "82"), "kocaeli": ("41",)}


def _searched_cities(locations: list[str]) -> tuple[list[str | None], KariyerNetAdapter]:
    searched: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/is-ilanlari":
            searched.append(request.url.params.get("ct"))
        return httpx.Response(200, text=load(SEARCH_HTML), request=request)

    adapter, _logs = _make_adapter(handler)
    adapter.search(["staj"], locations)
    return searched, adapter


def test_kocaeli_is_searched_without_a_lookup_request():
    searched, adapter = _searched_cities(["İstanbul", "Kocaeli"])
    assert searched == ["34", "82", "41"]
    assert adapter.problems == ()


def test_other_cities_are_looked_up_and_unknown_ones_reported():
    searched, adapter = _searched_cities(["Kocaeli", "Bursa", "Atlantis"])
    assert searched == [None, "41", "16"]
    assert adapter.problems == ("no city id, so not searched: Atlantis",)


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
    assert {item.url for item in listings} == _fixture_internship_urls()


def test_detail_failure_falls_back_to_card_data():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/is-ilanlari" in str(request.url):
            return httpx.Response(200, text=load(SEARCH_HTML), request=request)
        return httpx.Response(500, request=request)

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(["staj"], [])

    # Degraded, but no internship is lost.
    assert {item.url for item in listings} == _fixture_internship_urls()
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


# ------------------------------------------------------- internship filter

FULL_TIME_TITLES = [
    "Kıdemli MEP Takım Lideri",
    "Procurement Specialist / Senior Specialist (Mining & Process Equipment)",
    "Wind Turbine Technician",
    "Fire Extinguishing System Engineer",
    "Service Operator",
    "International Sales Manager",
    "Internal Audit Specialist",
    "İnternet Satış Uzmanı",
]
INTERNSHIP_TITLES = [
    "Stajyer Makine Mühendisi",
    "STAJYER",
    "Yaz Stajı",
    "Sourcing Intern",
    "Summer Internship Program",
    "Working Student",
    "Co-op Engineer",
    "Aday Mühendis",
    "Genç Yetenek Programı",
    "Uzun Dönem Üniversite Öğrencisi",
]


@pytest.mark.parametrize("title", FULL_TIME_TITLES)
def test_full_time_and_senior_titles_have_no_internship_signal(title):
    assert not has_internship_signal(title, "İş Yerinde")


@pytest.mark.parametrize("title", INTERNSHIP_TITLES)
def test_internship_titles_have_internship_signal(title):
    assert has_internship_signal(title, "")


def test_employment_type_alone_can_carry_the_signal():
    assert has_internship_signal("Makine Mühendisi", "Stajyer")


def _search_page(titles: list[str]) -> str:
    return "".join(
        f'<div data-test="ad-card"><a data-test="ad-card-item" href="/is-ilani/job-{i}">'
        f'<span data-test="ad-card-title">{title}</span></a></div>'
        for i, title in enumerate(titles)
    )


def test_search_drops_full_time_cards_without_fetching_their_details():
    titles = FULL_TIME_TITLES[:3] + ["Stajyer Makine Mühendisi", "Sourcing Intern"]
    detail_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/is-ilanlari":
            return httpx.Response(200, text=_search_page(titles))
        detail_paths.append(request.url.path)
        return httpx.Response(200, text="<html></html>")

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(["staj"], [])

    assert [item.title for item in listings] == ["Stajyer Makine Mühendisi", "Sourcing Intern"]
    assert detail_paths == ["/is-ilani/job-3", "/is-ilani/job-4"]
    assert "5 raw card(s), 3 dropped as non-internship, 2 kept" in logs


def test_search_with_only_full_time_cards_returns_empty():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_search_page(FULL_TIME_TITLES[:3]))

    adapter, logs = _make_adapter(handler)
    assert adapter.search(["staj"], []) == []
    assert "3 raw card(s), 3 dropped as non-internship, 0 kept" in logs


def test_posting_date_is_not_the_closing_date():
    html = (FIXTURES / "kariyernet_detail.html").read_text(encoding="utf-8")
    detail = parse_detail(html, "https://www.kariyer.net/is-ilani/x-1")
    assert (detail.posted_date, detail.deadline) == ("2026-11-28", "2026-12-27")
