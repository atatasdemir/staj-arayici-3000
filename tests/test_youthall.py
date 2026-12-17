"""Youthall parsing tests - saved HTML fixtures only, never live requests.

Fixture files were fetched once from youthall.com during milestone 2
(polite, with delays) and are committed under tests/fixtures/ so selector
breakage is caught offline.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.youthall import (
    MAX_PAGES,
    SEARCH_URL,
    YouthallAdapter,
    domain_terms,
    extract_contacts,
    html_to_text,
    is_relevant,
    match_cities,
    next_page_url,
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

    # 1st request: the list without cities (to learn the city ids); 2nd: the same
    # list with city[]. Neither carries a query.
    assert len(search_requests) == 2
    for request in search_requests:
        assert "query" not in request.url.params
        assert request.url.params.get_list("type[]") == ["internship", "mt_internship"]
    assert search_requests[1].url.params.get_list("city[]") == ["1"]
    assert len(listings) == 6  # 7 cards, minus "Sales - Marketing Intern"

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
    assert len(listings) == 6


def test_detail_failure_falls_back_to_card_data():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/en/jobs/" in str(request.url):
            return httpx.Response(200, text=load(SEARCH_HTML), request=request)
        return httpx.Response(500, request=request)

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(["staj"], [])

    # No description could be read, so nothing is judged irrelevant by it;
    # only the sales title is dropped.
    assert len(listings) == 6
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
    assert adapter.skip_expiry
    assert any("no internships listed" in message for message in logs)


# ------------------------------- broad list fetch + client-side filtering

# Only multi-word keywords, none of which Youthall's own search can answer.
KEYWORDS = [
    "makine mühendisliği stajı",
    "mechanical engineering intern",
    "stajyer mühendis",
    "otomotiv staj",
    "üretim mühendisliği staj",
    "tasarım mühendisliği staj",
]
CITY_PANEL = (
    '<input name="city[]" value="1"><span>İstanbul</span>'
    '<input name="city[]" value="52"><span>Kocaeli</span>'
)
# slug -> (title, description), modelled on real postings from the site.
POSTINGS = {
    "sefine": (
        "Sefine Uzun Dönem Staj Programı",
        "Mühendislikten işletme bölümlerine kadar tüm bölümlerde okuyan stajyerler bekliyoruz.",
    ),
    "cimsa": (
        "Global Build-On Plus Internship Program",
        "Students in engineering departments such as Mechanical, Chemical and Mining.",
    ),
    "tofas": (
        "Tofaş Uzun Dönem Staj Programı",
        "Otomotiv sektörünü üretim hattında, gerçek projelerle tanıma fırsatı.",
    ),
    "ef": (
        "Sales - Marketing Intern",
        "3. ve 4. sınıf öğrencileri ve yeni mezunlar; tüm bölümlerden başvurabilir.",
    ),
    "etstur": (
        "Kariyere Erken Rezervasyon!",
        "Staj programımız geleceğin turizm profesyonellerini yetiştirmek için tasarlandı.",
    ),
    "hukuk": (
        "Hukuk Stajyeri",
        "Üretim sektörünün lider şirketinde, hukuk fakültesi öğrencileri için.",
    ),
    "pazarlama": (
        "Pazarlama Stajyeri",
        "Sosyal medya ve içerik üretimine ilgi duyan öğrenciler.",
    ),
}


def _list_page(titles: dict[str, str], next_href: str = "") -> str:
    cards = "".join(
        f'<div class="jobs"><a href="https://www.youthall.com/tr/{slug}/">'
        f'<div class="jobs-content-title"><h5>{title}</h5></div></a></div>'
        for slug, title in titles.items()
    )
    pager = f'<a class="page-link" rel="next" href="{next_href}">Next</a>' if next_href else ""
    return (
        f'{CITY_PANEL}<div id="internshipsGrid">{cards}</div>'
        f'<div class="c-jobs-section-head"></div>{pager}'
    )


def _detail_page(title: str, description: str) -> str:
    posting = {"@type": "JobPosting", "title": title, "description": description}
    body = json.dumps(posting, ensure_ascii=False)
    return f'<script type="application/ld+json">{body}</script>'


def _site(postings: dict[str, tuple[str, str]]):
    """A fake Youthall with `postings` on one list page, plus a log of requests."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/en/jobs/":
            titles = {slug: title for slug, (title, _) in postings.items()}
            return httpx.Response(200, text=_list_page(titles))
        title, description = postings[request.url.path.split("/")[2]]
        return httpx.Response(200, text=_detail_page(title, description))

    return handler, requests


def test_multi_word_keywords_are_never_sent_to_the_site():
    handler, requests = _site(POSTINGS)
    adapter, _logs = _make_adapter(handler)

    listings = adapter.search(KEYWORDS, ["İstanbul", "Kocaeli"])

    assert listings  # this used to be 0
    list_requests = [r for r in requests if r.url.path == "/en/jobs/"]
    # One fetch to learn the city ids, one for the list - not one per keyword.
    assert [r.url.params.get_list("city[]") for r in list_requests] == [[], ["1", "52"]]
    assert all("query" not in r.url.params for r in requests)


def test_keeps_engineering_programs_and_drops_unrelated_postings():
    handler, _requests = _site(POSTINGS)
    adapter, logs = _make_adapter(handler)

    listings = adapter.search(KEYWORDS, [])

    assert [listing.title for listing in listings] == [
        "Sefine Uzun Dönem Staj Programı",
        "Global Build-On Plus Internship Program",
        "Tofaş Uzun Dönem Staj Programı",
    ]
    assert "7 raw card(s), 3 kept, 4 dropped as unrelated" in logs
    assert not adapter.skip_expiry


def test_sales_and_law_titles_are_dropped_without_fetching_their_pages():
    handler, requests = _site(POSTINGS)
    adapter, _logs = _make_adapter(handler)

    adapter.search(KEYWORDS, [])

    fetched = [r.url.path.split("/")[2] for r in requests if r.url.path != "/en/jobs/"]
    assert fetched == ["sefine", "cimsa", "tofas", "etstur", "pazarlama"]


@pytest.mark.parametrize(
    "title, description",
    [
        ("Yaz Stajı", "Tüm bölümlerden öğrenciler başvurabilir."),
        ("Summer Program", "Open to all majors and open to all disciplines."),
        ("a Yetenek 3", "Makine Mühendisliği bölümlerinde öğrenim gören adaylar."),
        ("MMO Akademi 2027", "Makina Mühendisleri Odası iş birliğiyle."),
        ("Bahar Dönemi Staj Programı", "Üretim ve operasyon süreçlerini yerinde tanıma."),
        ("Otomotiv Stajyeri", ""),
        ("Tasarım Stajyeri", ""),
        ("Satış Mühendisi Stajyeri", "Sahada müşteri ziyaretleri."),
        ("Technical Sales Engineer Intern", ""),
    ],
)
def test_relevant_postings(title, description):
    assert is_relevant(title, description, domain_terms(KEYWORDS))


@pytest.mark.parametrize(
    "title, description",
    [
        # Another field by title, whatever the description says.
        ("Sales - Marketing Intern", "Tüm bölümlerden başvurabilir."),
        ("Otogaz Satış Stajyeri", "İşletme, İktisat veya Mühendislik bölümlerinden."),
        ("Turizm Stajyeri", "Tüm bölümlerden başvurabilirsin."),
        ("Legal Intern", "Join a leading engineering company."),
        ("Hukuk Stajyeri", "Üretim sektörünün lider şirketi."),
        # A term appears, but says nothing about the job.
        ("Pazarlama Stajyeri", "İçerik üretimine ilgi duyman."),
        ("Communication Intern", "Ajanslar ve tasarım ekipleriyle birlikte çalış."),
        ("Design Intern", "We have decades of expertise in software engineering."),
        ("Finans Stajyeri", "Tüm bölümlerle yakın çalışacaksın."),
        # No field information at all.
        ("Medical Affairs Intern", "Tıp veya Eczacılık öğrencisi."),
        ("Foreign Trade Intern", "Business Administration, Economics or Logistics students."),
    ],
)
def test_unrelated_postings(title, description):
    assert not is_relevant(title, description, domain_terms(KEYWORDS))


def test_field_terms_come_from_the_configured_keywords():
    assert domain_terms(["makine mühendisliği stajı", "otomotiv staj"]) == {
        "makine",
        "muhendis",
        "otomotiv",
    }
    posting = ("Uzun Dönem Staj", "Robotik laboratuvarında çalışacaksın.")
    assert is_relevant(*posting, domain_terms(["robotik staj"]))
    assert not is_relevant(*posting, domain_terms(["otomotiv staj"]))


def test_posting_whose_description_cannot_be_read_is_kept():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/en/jobs/":
            return httpx.Response(200, text=_list_page({"intern": "Summer Internship"}))
        return httpx.Response(404)

    adapter, _logs = _make_adapter(handler)
    assert [listing.title for listing in adapter.search(KEYWORDS, [])] == ["Summer Internship"]


# -------------------------------------------------------------- pagination


def test_next_page_url_from_real_pages():
    assert next_page_url(load(JOBS_HTML), SEARCH_URL) == f"{SEARCH_URL}?page=2"
    assert next_page_url(load(SEARCH_HTML), SEARCH_URL) == ""


def test_follows_next_links_until_the_last_page():
    list_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/en/jobs/":
            return httpx.Response(200, text=_detail_page("Staj", "Makine mühendisliği."))
        list_requests.append(request)
        if request.url.params.get("page") == "2":
            return httpx.Response(200, text=_list_page({"second": "İkinci Staj"}))
        # As on the live site: filters rewritten into the link, "&" escaped.
        href = "/en/jobs/?type%5B0%5D=internship&amp;city%5B0%5D=1&amp;page=2"
        return httpx.Response(200, text=_list_page({"first": "Birinci Staj"}, href))

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(KEYWORDS, ["İstanbul"])

    assert [listing.url for listing in listings] == [
        "https://www.youthall.com/tr/first/",
        "https://www.youthall.com/tr/second/",
    ]
    assert len(list_requests) == 3  # city ids, page 1, page 2
    assert dict(list_requests[2].url.params) == {
        "type[0]": "internship", "city[0]": "1", "page": "2",
    }
    assert "2 raw card(s), 2 kept, 0 dropped as unrelated" in logs
    assert not adapter.skip_expiry


def test_failing_later_page_keeps_earlier_results_and_skips_expiry():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/en/jobs/":
            return httpx.Response(200, text=_detail_page("Staj", "Makine mühendisliği."))
        if "page" in request.url.params:
            return httpx.Response(500)
        return httpx.Response(200, text=_list_page({"first": "Birinci Staj"}, "?page=2"))

    adapter, logs = _make_adapter(handler)
    listings = adapter.search(KEYWORDS, [])

    assert len(listings) == 1
    assert adapter.skip_expiry
    assert any("could not read results page 2" in message for message in logs)


def test_pagination_stops_at_the_page_cap():
    pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/en/jobs/":
            return httpx.Response(200, text=_detail_page("Staj", "Makine mühendisliği."))
        page = int(request.url.params.get("page", "1"))
        pages.append(page)
        return httpx.Response(
            200, text=_list_page({f"job-{page}": "Staj"}, f"?page={page + 1}")
        )

    adapter, _logs = _make_adapter(handler)
    adapter.search(KEYWORDS, [])

    assert pages == list(range(1, MAX_PAGES + 1))
    assert adapter.skip_expiry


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
