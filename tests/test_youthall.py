"""Youthall parsing tests - saved HTML fixtures only, never live requests.

Fixture files were fetched once from youthall.com during milestone 2
(polite, with delays) and are committed under tests/fixtures/ so selector
breakage is caught offline.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.youthall import (
    YouthallAdapter,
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


SEARCH_HTML = "youthall_search.html"
EMPTY_HTML = "youthall_search_empty.html"
DETAIL_HTML = "youthall_detail.html"
JOBS_HTML = "youthall_jobs.html"


# ------------------------------------------------------------- search page


def test_parse_search_cards_from_fixture():
    cards = parse_search_cards(load(SEARCH_HTML))
    assert len(cards) == 7
    first = cards[0]
    assert first.url == "https://www.youthall.com/tr/sefine/sefine-uzun-donem-staj-programi_5/"
    assert first.title == "Sefine Uzun Dönem Staj Programı"
    assert first.company == "Sefine Tersanesi"  # logo alt minus trailing "logo"
    assert first.location == "İstanbul"  # multi-city "+" suffix stripped
    assert first.employment_type == "Internship"
    assert first.snippet  # visible card text, not invented
    # Talent Programs use a different URL pattern and must never leak in.
    assert all("talent-programs" not in card.url for card in cards)
    assert all(card.url.startswith("https://www.youthall.com/") for card in cards)


def test_parse_search_cards_empty_results():
    assert parse_search_cards(load(EMPTY_HTML)) == []


def test_parse_search_cards_no_grid_is_empty():
    assert parse_search_cards("<html><body>blocked or redesigned</body></html>") == []


# --------------------------------------------------------------- city map


def test_parse_city_map_from_filter_panel():
    city_map = parse_city_map(load(JOBS_HTML))
    assert city_map["İstanbul"] == "1"
    assert city_map["Kocaeli"] == "52"
    assert city_map["Ankara"] == "2"
    assert len(city_map) >= 10


def test_match_cities_folds_turkish_and_reports_unmatched():
    city_map = parse_city_map(load(JOBS_HTML))
    ids, unmatched = match_cities(["İstanbul", "istanbul", "Atlantis"], city_map)
    assert ids == ["1"]  # deduped, config order
    assert unmatched == ["Atlantis"]


# ------------------------------------------------------------ detail page


def test_parse_detail_json_ld_from_fixture():
    url = "https://www.youthall.com/en/cimsa/global-build-on-plus-internship-program_16/"
    detail = parse_detail(load(DETAIL_HTML), url)
    assert detail is not None
    assert detail.title == "Global Build-On Plus Internship Program"
    assert detail.company == "Çimsa"
    assert detail.posted_date == "2026-11-09"
    assert detail.deadline == "2026-12-04"  # validThrough truncated to the date
    assert detail.employment_type == "INTERN"
    assert detail.apply_url == "https://www.youthall.com/en/internship/100000034/apply/"
    assert detail.company_url == "https://cimsa.com.tr/tr"  # sameAs, not youthall profile
    assert "Afyonkarahisar" in detail.location
    # Description is plain text now (no HTML tags), from the real page content.
    assert "Are you ready to lay the foundations" in detail.description
    assert "<p>" not in detail.description
    # This listing writes no contact info - never invent any.
    assert detail.contact_email == ""
    assert detail.contact_phone == ""


def test_parse_detail_without_json_ld_returns_none():
    assert parse_detail("<html><body>nothing here</body></html>", "https://x/") is None


# --------------------------------------------------------- text + contacts


def test_html_to_text_flattens_markup():
    assert html_to_text("<p>Hello <strong>world</strong></p><p>Second</p>") == (
        "Hello world\nSecond"
    )
    assert html_to_text("") == ""


def test_extract_contacts_reads_only_what_is_written():
    assert extract_contacts("") == ("", "")
    email, phone = extract_contacts(
        "Başvuru için CV'nizi staj@ornek-sirket.com adresine gönderin.\n"
        "Telefon: 0532 123 45 67"
    )
    assert email == "staj@ornek-sirket.com"
    assert phone == "0532 123 45 67"
    # A deadline date must not be mistaken for a phone number.
    assert extract_contacts("Son tarih 01.01.2027") == ("", "")


# ------------------------------------------------------------- the adapter


def _make_adapter(handler) -> tuple[YouthallAdapter, list[str]]:
    logs: list[str] = []
    http = HttpClient(
        0, 0, sleep=lambda _seconds: None, transport=httpx.MockTransport(handler)
    )
    adapter = YouthallAdapter(http, log=lambda msg, level="info": logs.append(msg))
    return adapter, logs


def test_search_composes_url_merges_details_and_applies_city_filter():
    search_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "/en/jobs/" in str(request.url):
            search_requests.append(request)
            return httpx.Response(200, text=load(SEARCH_HTML), request=request)
        return httpx.Response(200, text=load(DETAIL_HTML), request=request)

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(["staj"], ["İstanbul"])

    # 1st search: keyword only (city map not known yet); 2nd: redone with
    # city[] parsed from the page; then one detail fetch per unique card.
    assert len(search_requests) == 2
    first_params = search_requests[0].url.params
    assert first_params["query"] == "staj"
    assert first_params.get_list("type[]") == ["internship", "mt_internship"]
    assert search_requests[1].url.params.get_list("city[]") == ["1"]
    assert len(listings) == 7

    # Merge rules: JSON-LD wins for content, the card wins for display fields.
    top = listings[0]
    assert top.title == "Global Build-On Plus Internship Program"  # detail
    assert top.company == "Çimsa"  # detail
    assert top.location == "İstanbul"  # card (keeps the dedupe key stable)
    assert top.employment_type == "Internship"  # card (site's display text)
    assert top.apply_url.endswith("/apply/")  # detail
    assert top.posted_date == "2026-11-09"
    assert top.contact_email == ""  # nothing written, nothing invented
    assert any("city filter applied" in message for message in logs)


def test_search_without_cities_skips_the_refetch():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/en/jobs/" in str(request.url):
            return httpx.Response(200, text=load(SEARCH_HTML), request=request)
        return httpx.Response(200, text=load(DETAIL_HTML), request=request)

    search_count = 0

    def counting_handler(request: httpx.Request) -> httpx.Response:
        nonlocal search_count
        if "/en/jobs/" in str(request.url):
            search_count += 1
        return handler(request)

    adapter, _logs = _make_adapter(counting_handler)
    listings = adapter.search(["staj"], [])
    assert search_count == 1
    assert len(listings) == 7


def test_detail_failure_falls_back_to_card_data():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/en/jobs/" in str(request.url):
            return httpx.Response(200, text=load(SEARCH_HTML), request=request)
        return httpx.Response(500, request=request)

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(["staj"], [])

    assert len(listings) == 7  # degraded, but nothing is lost
    top = listings[0]
    assert top.title == "Sefine Uzun Dönem Staj Programı"  # card title
    assert top.description  # card snippet becomes the description
    assert top.employment_type == "Internship"
    assert top.apply_url == ""
    assert any("detail fetch failed" in message for message in logs)


def test_valid_zero_results_returns_empty_with_warning():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=load(EMPTY_HTML), request=request)

    adapter, logs = _make_adapter(handler)
    assert adapter.search(["makine mühendisliği stajı"], []) == []
    assert adapter.inconclusive
    assert any("0 results for every keyword" in message for message in logs)


def test_one_empty_keyword_does_not_hide_results_from_another():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/en/jobs/" not in str(request.url):
            return httpx.Response(200, text=load(DETAIL_HTML), request=request)
        name = SEARCH_HTML if request.url.params["query"] == "staj" else EMPTY_HTML
        return httpx.Response(200, text=load(name), request=request)

    adapter, _logs = _make_adapter(handler)
    listings = adapter.search(["makine mühendisliği stajı", "staj"], [])
    assert len(listings) == 7
    assert not adapter.inconclusive


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>blocked or redesigned</body></html>",
        '<div id="internshipsGrid"><div class="new-card-markup">Staj</div></div>',
        '<div class="c-jobs-empty">grid is gone</div>',
    ],
    ids=["unrelated-page", "grid-without-cards-or-marker", "marker-without-grid"],
)
def test_missing_page_structure_fails_the_source(html):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html, request=request)

    adapter, _logs = _make_adapter(handler)
    with pytest.raises(SourceError, match="page structure"):
        adapter.search(["staj"], [])


@pytest.mark.parametrize("status", [403, 500])
def test_http_error_fails_the_source(status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, request=request)

    adapter, _logs = _make_adapter(handler)
    with pytest.raises(SourceError, match=str(status)):
        adapter.search(["staj"], [])


def test_network_error_fails_the_source():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    adapter, _logs = _make_adapter(handler)
    with pytest.raises(SourceError, match="ConnectError"):
        adapter.search(["staj"], [])


@pytest.mark.parametrize("html_name, expired", [(EMPTY_HTML, False), (SEARCH_HTML, True)])
def test_expiry_is_skipped_only_for_an_all_empty_run(
    tmp_path, monkeypatch, html_name, expired
):
    from dataclasses import replace

    from internhunt import scrape
    from internhunt.config import default_config
    from internhunt.db import Database

    def handler(request: httpx.Request) -> httpx.Response:
        if "/en/jobs/" in str(request.url):
            return httpx.Response(200, text=load(html_name), request=request)
        return httpx.Response(200, text=load(DETAIL_HTML), request=request)

    monkeypatch.setattr(
        scrape,
        "HttpClient",
        lambda *_a: HttpClient(
            0, 0, sleep=lambda _s: None, transport=httpx.MockTransport(handler)
        ),
    )
    db = Database(tmp_path / "expiry.db")
    db.init()
    old = "2020-01-01T00:00:00+00:00"
    listing_id = db.insert_listing(
        {"title": "Kaydedilmis ilan", "sources": ["youthall"], "status": "saved",
         "url": "https://www.youthall.com/tr/eski/", "first_seen": old, "last_seen": old}
    )

    run = scrape.run_scrape(
        replace(default_config(), db_path=db.db_path, keywords=["staj"], cities=[]),
        sources=["youthall"],
    )

    assert run["status"] == "success"
    assert db.get_listing(listing_id)["status"] == ("expired" if expired else "saved")


def test_search_without_keywords_fails_fast():
    adapter, _logs = _make_adapter(
        lambda request: httpx.Response(200, text="unused", request=request)
    )
    with pytest.raises(SourceError, match="keywords"):
        adapter.search([], [])
