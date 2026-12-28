"""Koç Kariyerim parsing and adapter tests - saved HTML fixtures only.

Fixtures were saved from www.kockariyerim.com in Dec 2026 (trimmed to three
cards; the recruiter's name on the detail page was replaced). No live network.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.kockariyerim import (
    LIST_URL,
    KocKariyerimAdapter,
    city_ok,
    parse_detail,
    parse_list,
)

FIXTURES = Path(__file__).parent / "fixtures"
LIST_HTML = (FIXTURES / "kockariyerim_list.html").read_text(encoding="utf-8")
EMPTY_HTML = (FIXTURES / "kockariyerim_empty.html").read_text(encoding="utf-8")
DETAIL_HTML = (FIXTURES / "kockariyerim_detail.html").read_text(encoding="utf-8")
# The list fixture without its pagination link (a single-page list).
LIST_ONE_PAGE = LIST_HTML.replace('rel="next"', 'rel="nofollow"')
TOFAS_URL = (
    "https://www.kockariyerim.com/jobAd/"
    "tofaS-tedarikCi-kalite-ve-geliStirme-mUhendisi/c490d806-9524-440e-a24e-153deb65d3e9"
)


def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0, delay_max=0, sleep=lambda _s: None,
        transport=httpx.MockTransport(handler), max_attempts=1,
    )


def _adapter(handler, **kwargs):
    logs: list[tuple[str, str]] = []
    adapter = KocKariyerimAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg)), **kwargs
    )
    return adapter, logs


# ------------------------------------------------------------- parsing


def test_parse_list_cards_total_and_next():
    cards, total, next_url = parse_list(LIST_HTML)
    assert total == 40
    assert next_url == f"{LIST_URL}?pageIndex=2"
    assert [c["company"] for c in cards] == ["Düzey", "Beko", "Tofaş"]
    tofas = cards[2]
    assert tofas["title"] == "Tedarikçi Kalite ve Geliştirme Mühendisi"
    assert tofas["location"] == "Bursa, Türkiye"  # "Bursa/ Türkiye" on the card
    assert tofas["url"] == TOFAS_URL
    assert cards[1]["location"] == ""  # Beko card has no location


def test_parse_list_empty_state():
    assert parse_list(EMPTY_HTML) == ([], 0, None)


def test_parse_list_unknown_page():
    assert parse_list("<html><body>maintenance</body></html>") == ([], None, None)


def test_parse_detail_fields():
    detail = parse_detail(DETAIL_HTML)
    assert detail["title"] == "Tedarikçi Kalite ve Geliştirme Mühendisi"
    assert detail["company"] == "Tofaş"
    assert detail["location"].startswith("Bursa")
    assert detail["deadline"] == "2026-12-24"
    assert detail["description"]
    assert "Ad Soyad" not in detail["description"]  # recruiter is never stored


@pytest.mark.parametrize(
    "location, expected",
    [
        ("İstanbul, Türkiye", True),
        ("Kocaeli, Türkiye", True),
        ("Bursa, Türkiye", False),
        ("", True),
        ("Türkiye", True),
    ],
)
def test_city_ok(location, expected):
    assert city_ok(location, ["İstanbul", "Kocaeli"]) is expected


def test_city_ok_without_cities_keeps_everything():
    assert city_ok("Bursa, Türkiye", [])


# ------------------------------------------------------------- adapter


def _site(staj_html=LIST_ONE_PAGE, full_pages=(LIST_ONE_PAGE,), fail=()):
    """Handler: Staj-type list, full list pages, Tofaş detail; others 404."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        if any(part in url for part in fail):
            return httpx.Response(500, text="boom")
        if url.startswith(LIST_URL):
            if request.url.params.get("jobAdTypes") == "4":
                return httpx.Response(200, text=staj_html)
            index = int(request.url.params.get("pageIndex", "1"))
            return httpx.Response(200, text=full_pages[index - 1])
        if url == TOFAS_URL:
            return httpx.Response(200, text=DETAIL_HTML)
        return httpx.Response(404, text="")

    return handler, seen


def test_search_staj_type_cards_become_listings():
    handler, _seen = _site()
    adapter, _logs = _adapter(handler)
    listings = adapter.search([], [])
    assert len(listings) == 3
    assert {item.employment_type for item in listings} == {"Staj"}
    tofas = next(item for item in listings if item.company == "Tofaş")
    assert tofas.deadline == "2026-12-24"
    assert tofas.description
    assert tofas.apply_url == TOFAS_URL
    assert adapter.skip_expiry is False


def test_search_full_list_needs_internship_title():
    handler, _seen = _site(staj_html=EMPTY_HTML)
    adapter, logs = _adapter(handler)
    # None of the three full-list titles says staj/intern.
    assert adapter.search([], []) == []
    assert any("no internship postings open" in msg for _, msg in logs)


def test_search_full_list_internship_title_is_kept():
    intern_page = LIST_ONE_PAGE.replace("Lead - Internal Audit", "Internal Audit Stajyeri")
    handler, _seen = _site(staj_html=EMPTY_HTML, full_pages=(intern_page,))
    adapter, _logs = _adapter(handler)
    listings = adapter.search([], [])
    assert [item.title for item in listings] == ["Internal Audit Stajyeri"]
    assert listings[0].employment_type == "Staj"


def test_search_follows_pagination():
    handler, seen = _site(full_pages=(LIST_HTML, EMPTY_HTML))
    adapter, _logs = _adapter(handler)
    adapter.search([], [])
    assert any("pageIndex=2" in url for url in seen)
    assert adapter.skip_expiry is False


def test_search_later_page_failure_keeps_earlier_and_skips_expiry():
    handler, _seen = _site(full_pages=(LIST_HTML,), fail=("pageIndex=2",))
    adapter, logs = _adapter(handler)
    listings = adapter.search([], [])
    assert len(listings) == 3
    assert adapter.skip_expiry is True
    assert any(level == "warning" and "page 2 failed" in msg for level, msg in logs)


def test_search_first_page_failure_raises():
    handler, _seen = _site(fail=("jobAdTypes=4",))
    adapter, _logs = _adapter(handler)
    with pytest.raises(SourceError):
        adapter.search([], [])


def test_search_changed_structure_raises():
    handler, _seen = _site(staj_html="<html><body>new design</body></html>")
    adapter, _logs = _adapter(handler)
    with pytest.raises(SourceError, match="structure changed"):
        adapter.search([], [])


def test_search_city_filter():
    handler, _seen = _site()
    adapter, logs = _adapter(handler)
    listings = adapter.search([], ["İstanbul", "Kocaeli"])
    # Bursa (Tofaş) is dropped; the location-less Beko card is kept.
    assert sorted(item.company for item in listings) == ["Beko", "Düzey"]
    assert any("outside the configured cities" in msg for _, msg in logs)


def test_search_company_filter_is_case_and_accent_insensitive():
    handler, _seen = _site()
    adapter, _logs = _adapter(handler, companies=["TOFAS"])
    listings = adapter.search([], [])
    assert [item.company for item in listings] == ["Tofaş"]


def test_search_detail_failure_keeps_card():
    handler, _seen = _site()
    adapter, logs = _adapter(handler)
    listings = adapter.search([], [])
    beko = next(item for item in listings if item.company == "Beko")
    assert beko.description == "" and beko.deadline is None
    assert any("detail failed" in msg for _, msg in logs)


def test_job_count_without_cards_means_the_page_changed():
    html = '<span id="totalJobAdCount">40</span>'
    handler, _seen = _site(staj_html=EMPTY_HTML, full_pages=(html,))
    adapter, _logs = _adapter(handler)
    with pytest.raises(SourceError, match="says 40 job"):
        adapter.search([], [])
