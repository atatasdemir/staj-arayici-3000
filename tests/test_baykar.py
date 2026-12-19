"""Baykar (kariyer.baykartech.com) parsing and adapter tests - saved fixtures only.

The JSON and HTML fixtures were saved from the live site in Dec 2026 (trimmed).
In baykar_programs_page2.json the one program's ``stop_application`` was set
to true to test filtering. No live network.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.baykar import (
    PROGRAMS_URL,
    STAJ_PAGE_URL,
    TYPES_URL,
    BaykarAdapter,
    internship_types,
    open_programs,
    parse_detail,
    season_deadlines,
)

FIXTURES = Path(__file__).parent / "fixtures"
TYPES = json.loads((FIXTURES / "baykar_types.json").read_text(encoding="utf-8"))
PAGE1 = json.loads((FIXTURES / "baykar_programs_page1.json").read_text(encoding="utf-8"))
PAGE2 = json.loads((FIXTURES / "baykar_programs_page2.json").read_text(encoding="utf-8"))
STAJ_HTML = (FIXTURES / "baykar_staj.html").read_text(encoding="utf-8")
DETAIL_HTML = (FIXTURES / "baykar_detail.html").read_text(encoding="utf-8")
DETAIL_PREFIX = "https://kariyer.baykartech.com/tr/acik-pozisyonlar/detay/"


def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0, delay_max=0, sleep=lambda _s: None,
        transport=httpx.MockTransport(handler), max_attempts=1,
    )


def _site(types=TYPES, fail=(), staj_html=STAJ_HTML):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        if any(part in url for part in fail):
            return httpx.Response(500, text="boom")
        if url.startswith(TYPES_URL):
            return httpx.Response(200, json=types)
        if url.startswith(PROGRAMS_URL):
            page = request.url.params.get("page", "1")
            assert request.url.params.get("type") == "305"
            return httpx.Response(200, json=PAGE1 if page == "1" else PAGE2)
        if url == STAJ_PAGE_URL:
            return httpx.Response(200, text=staj_html)
        if url.startswith(DETAIL_PREFIX):
            return httpx.Response(200, text=DETAIL_HTML)
        return httpx.Response(404, text="")

    return handler, seen


def _adapter(handler, db=None):
    logs: list[tuple[str, str]] = []
    adapter = BaykarAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg)), db=db
    )
    return adapter, logs


class FakeDb:
    def __init__(self, known: set[str]):
        self.known = known

    def has_description_for_url(self, url: str) -> bool:
        return url in self.known


# ------------------------------------------------------------- parsing


def test_internship_types():
    assert [t["id"] for t in internship_types(TYPES)] == [305]


def test_internship_types_bad_response():
    with pytest.raises(SourceError):
        internship_types({"detail": "error"})


def test_open_programs_drops_stopped():
    assert len(open_programs(PAGE1)) == 2
    assert open_programs(PAGE2) == []


def test_season_deadlines():
    assert season_deadlines(STAJ_HTML) == {
        "2027 yaz donemi staj": "2027-01-15",
        "2027 bahar donemi staj": "2026-10-14",
    }


def test_parse_detail():
    text = parse_detail(DETAIL_HTML)
    assert text.startswith("Firmamızın")
    assert "\n- " in text  # list items keep a bullet
    assert parse_detail("<html></html>") == ""


# ------------------------------------------------------------- adapter


def test_search_lists_open_programs_with_deadline():
    handler, seen = _site()
    adapter, logs = _adapter(handler)
    listings = adapter.search([], [])
    assert len(listings) == 2  # page 2's only program stopped taking applications
    assert any("page=2" in url for url in seen)
    item = listings[0]
    assert item.company == "Baykar"
    assert item.title == "2027 Yaz Dönemi Staj | Konfigürasyon Yönetimi (Mühendis)"
    assert item.url == DETAIL_PREFIX + "2027-yaz-donemi-staj-konfigurasyon-yonetimi-muhend"
    assert item.apply_url == item.url
    assert item.deadline == "2027-01-15"
    assert item.employment_type == "2027 Yaz Dönemi Staj (Mühendis)"
    assert item.description
    assert adapter.skip_expiry is False
    assert any("2 detail page(s) fetched" in msg for _, msg in logs)


def test_search_skips_known_details():
    known = DETAIL_PREFIX + "2027-yaz-donemi-staj-konfigurasyon-yonetimi-muhend"
    handler, seen = _site()
    adapter, logs = _adapter(handler, db=FakeDb({known}))
    listings = adapter.search([], [])
    assert known not in seen
    assert [bool(item.description) for item in listings] == [False, True]
    assert any("1 detail page(s) fetched" in msg for _, msg in logs)


def test_search_no_internship_type_open():
    handler, _seen = _site(types={"count": 1, "next": None, "results": [{"id": 1, "text": "İş"}]})
    adapter, logs = _adapter(handler)
    assert adapter.search([], []) == []
    assert adapter.skip_expiry is True
    assert any("no internship application type" in msg for _, msg in logs)


def test_search_deadline_page_failure_is_not_fatal():
    handler, _seen = _site(fail=(STAJ_PAGE_URL,))
    adapter, logs = _adapter(handler)
    listings = adapter.search([], [])
    assert len(listings) == 2
    assert all(item.deadline is None for item in listings)
    assert any(level == "warning" and "deadlines" in msg for level, msg in logs)


def test_search_later_program_page_failure_skips_expiry():
    handler, _seen = _site(fail=("page=2",))
    adapter, _logs = _adapter(handler)
    assert len(adapter.search([], [])) == 2
    assert adapter.skip_expiry is True


def test_search_types_failure_raises():
    handler, _seen = _site(fail=(TYPES_URL,))
    adapter, _logs = _adapter(handler)
    with pytest.raises(SourceError):
        adapter.search([], [])


def test_search_non_json_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>login</html>")

    adapter, _logs = _adapter(handler)
    with pytest.raises(SourceError, match="did not return JSON"):
        adapter.search([], [])
