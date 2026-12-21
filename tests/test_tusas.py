"""TUSAŞ (kariyer.tusas.com) parsing and adapter tests - saved HTML fixtures only.

Fixtures were saved from the live site in Dec 2026 (trimmed). No live network.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.tusas import (
    LIST_URL,
    TusasAdapter,
    parse_deadline,
    parse_detail,
    parse_list,
)

FIXTURES = Path(__file__).parent / "fixtures"
LIST_HTML = (FIXTURES / "tusas_list.html").read_text(encoding="utf-8")
EMPTY_HTML = (FIXTURES / "tusas_empty.html").read_text(encoding="utf-8")
DETAIL_HTML = (FIXTURES / "tusas_detail.html").read_text(encoding="utf-8")
# The list with one position renamed to an internship, to test the filter.
INTERN_HTML = LIST_HTML.replace("Kurumsal Kaynak Yönetim Mühendisi", "Kurumsal Kaynak Yönetimi Stajyeri")
INTERN_URL = "https://kariyer.tusas.com/ilan-detay/kurumsal-kaynak-yonetim-muhendisi"


def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0, delay_max=0, sleep=lambda _s: None,
        transport=httpx.MockTransport(handler), max_attempts=1,
    )


def _adapter(list_html: str, detail_status: int = 200):
    logs: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == LIST_URL:
            return httpx.Response(200, text=list_html)
        if str(request.url) == INTERN_URL:
            return httpx.Response(detail_status, text=DETAIL_HTML)
        return httpx.Response(404, text="")

    adapter = TusasAdapter(_make_http(handler), log=lambda msg, level="info": logs.append((level, msg)))
    return adapter, logs


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Son başvuru: Ara, 31 2026", "2026-12-31"),
        ("Son başvuru: Şub, 5 2027", "2027-02-05"),
        ("Son başvuru: Oca, 15 2027", "2027-01-15"),
        ("Son başvuru: Xyz, 15 2027", None),
        ("", None),
    ],
)
def test_parse_deadline(raw, expected):
    assert parse_deadline(raw) == expected


def test_parse_list():
    cards, total = parse_list(LIST_HTML)
    assert total == 5
    assert len(cards) == 5
    first = cards[0]
    assert first == {
        "title": "Genel Başvuru - Mühendis",
        "category": "Mühendis",
        "location": "Ankara",
        "work_type": "Tam Zamanlı",
        "deadline": "2026-12-31",
        "url": "https://kariyer.tusas.com/ilan-detay/genel-basvuru-muhendis",
    }


def test_parse_list_empty_and_unknown():
    assert parse_list(EMPTY_HTML) == ([], 0)
    assert parse_list("<html><body>new design</body></html>") == ([], None)


def test_parse_detail():
    detail = parse_detail(DETAIL_HTML)
    assert detail["title"] == "Kurumsal Kaynak Yönetim Mühendisi"
    assert detail["apply_url"].startswith("https://basvuru.tai.com.tr/")
    assert "- SQL" in detail["description"]
    assert "Bize Ne Katacaksın?" in detail["description"]
    assert "•" not in detail["description"]


def test_search_keeps_only_internships():
    adapter, logs = _adapter(LIST_HTML)
    assert adapter.search([], []) == []
    assert adapter.skip_expiry is False
    assert any("5 open position(s), 0 internship(s)" in msg for _, msg in logs)


def test_search_internship_listing():
    adapter, _logs = _adapter(INTERN_HTML)
    listings = adapter.search(["makine"], ["İstanbul"])  # Ankara is kept: single company
    assert len(listings) == 1
    item = listings[0]
    assert item.title == "Kurumsal Kaynak Yönetimi Stajyeri"
    assert item.company == "TUSAŞ"
    assert item.location == "Ankara"
    assert item.deadline == "2026-12-31"
    assert item.employment_type == "Staj (Tam Zamanlı)"
    assert item.url == INTERN_URL
    assert item.apply_url.startswith("https://basvuru.tai.com.tr/")
    assert item.description


def test_search_detail_failure_keeps_card():
    adapter, logs = _adapter(INTERN_HTML, detail_status=500)
    listings = adapter.search([], [])
    assert listings[0].description == ""
    assert listings[0].apply_url == INTERN_URL
    assert any("detail failed" in msg for _, msg in logs)


def test_search_empty_state():
    adapter, _logs = _adapter(EMPTY_HTML)
    assert adapter.search([], []) == []
    assert adapter.skip_expiry is False


def test_search_changed_structure_raises():
    adapter, _logs = _adapter("<html><body>new design</body></html>")
    with pytest.raises(SourceError, match="structure changed"):
        adapter.search([], [])


def test_search_more_positions_than_cards_skips_expiry():
    html = LIST_HTML.replace('<span class="text-tusas-royal">5</span>', '<span class="text-tusas-royal">25</span>')
    adapter, logs = _adapter(html)
    adapter.search([], [])
    assert adapter.skip_expiry is True
    assert any(level == "warning" and "pagination" in msg for level, msg in logs)
