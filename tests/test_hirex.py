"""Hirex (app.gethirex.com) parsing and adapter tests - saved HTML fixtures only.

hirex_org.html is the real Mercedes-Benz Türk org page (Dec 2026) plus one
made-up FULL_TIME card (marked in the fixture) to test filtering. No live network.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.hirex import HirexAdapter, org_url, parse_detail, parse_org

FIXTURES = Path(__file__).parent / "fixtures"
ORG_HTML = (FIXTURES / "hirex_org.html").read_text(encoding="utf-8")
EMPTY_HTML = (FIXTURES / "hirex_empty.html").read_text(encoding="utf-8")
DETAIL_HTML = (FIXTURES / "hirex_detail.html").read_text(encoding="utf-8")
SLUG = "mercedes-benz-turk"
STAJ_URL = (
    "https://app.gethirex.com/o/mercedes-benz-turk/"
    "yr8bf8inuk5kcn2e--mbt-uzun-donem-yurtdisi-staj-programi/"
)


def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0, delay_max=0, sleep=lambda _s: None,
        transport=httpx.MockTransport(handler), max_attempts=1,
    )


def _adapter(handler, orgs=(SLUG,)):
    logs: list[tuple[str, str]] = []
    adapter = HirexAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg)), orgs=list(orgs)
    )
    return adapter, logs


def _site(pages: dict[str, str]):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in pages:
            return httpx.Response(200, text=pages[url])
        if url == STAJ_URL:
            return httpx.Response(200, text=DETAIL_HTML)
        return httpx.Response(404, text="")

    return handler


def test_org_url():
    assert org_url(SLUG) == "https://app.gethirex.com/o/mercedes-benz-turk/"


def test_parse_org_cards():
    cards, company = parse_org(ORG_HTML, org_url(SLUG))
    assert company == "Mercedes-Benz Türk"
    assert [c["employment_type"] for c in cards] == ["INTERNSHIP", "FULL_TIME"]
    assert cards[0]["title"] == "MBT Uzun Dönem Yurtdışı Staj Programı"
    assert cards[0]["url"] == STAJ_URL
    assert cards[0]["workplace"] == "Hibrit"


def test_parse_org_empty_state():
    assert parse_org(EMPTY_HTML, org_url(SLUG)) == ([], "Mercedes-Benz Türk")


def test_parse_org_without_heading_raises():
    with pytest.raises(SourceError):
        parse_org("<html><title>Not found</title><body></body></html>", org_url(SLUG))
    with pytest.raises(SourceError):  # the tab title alone proves nothing
        parse_org("<html><title>Açık İlanlar</title><body>Hata</body></html>", org_url(SLUG))


def test_parse_detail():
    detail = parse_detail(DETAIL_HTML)
    assert detail["title"] == "MBT Uzun Dönem Yurtdışı Staj Programı"
    assert detail["company"] == "Mercedes-Benz Türk"
    assert "interns" in detail["description"]


def test_search_keeps_only_internships():
    adapter, logs = _adapter(_site({org_url(SLUG): ORG_HTML}))
    listings = adapter.search(["makine"], ["Kocaeli"])
    # Keywords and cities never drop postings on a single-company page.
    assert len(listings) == 1
    item = listings[0]
    assert item.title == "MBT Uzun Dönem Yurtdışı Staj Programı"
    assert item.company == "Mercedes-Benz Türk"
    assert item.employment_type == "Staj (Hibrit)"
    assert item.url == item.apply_url == STAJ_URL
    assert item.description
    assert adapter.skip_expiry is False
    assert any("2 open posting(s), 1 internship(s)" in msg for _, msg in logs)


def test_search_internship_title_on_other_type_is_kept():
    html = ORG_HTML.replace("Üretim Mühendisi", "Üretim Mühendisliği Stajyeri")
    adapter, _logs = _adapter(_site({org_url(SLUG): html}))
    assert len(adapter.search([], [])) == 2


def test_search_empty_org():
    adapter, _logs = _adapter(_site({org_url(SLUG): EMPTY_HTML}))
    assert adapter.search([], []) == []
    assert adapter.skip_expiry is False


def test_search_requires_orgs():
    adapter, _logs = _adapter(_site({}), orgs=())
    with pytest.raises(SourceError, match="hirex_orgs"):
        adapter.search([], [])


def test_search_one_failing_org_is_isolated():
    adapter, logs = _adapter(_site({org_url(SLUG): ORG_HTML}), orgs=(SLUG, "gone-org"))
    listings = adapter.search([], [])
    assert len(listings) == 1
    assert adapter.skip_expiry is True
    assert any(level == "warning" and "gone-org" in msg for level, msg in logs)


def test_search_all_orgs_failing_raises():
    adapter, _logs = _adapter(_site({}))
    with pytest.raises(SourceError, match="every org page failed"):
        adapter.search([], [])


def test_search_detail_failure_keeps_card():
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == org_url(SLUG):
            return httpx.Response(200, text=ORG_HTML)
        return httpx.Response(500, text="")

    adapter, logs = _adapter(handler)
    listings = adapter.search([], [])
    assert listings[0].description == ""
    assert listings[0].company == "Mercedes-Benz Türk"
    assert any("detail failed" in msg for _, msg in logs)


def test_job_links_without_readable_cards_mean_the_page_changed():
    with pytest.raises(SourceError, match="structure changed"):
        parse_org(ORG_HTML.replace("job-card", "posting"), org_url(SLUG))
