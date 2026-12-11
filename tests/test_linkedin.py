"""LinkedIn parsing/import tests - saved HTML fixtures only, never live requests."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.import_url import ImportURLError, fetch_listing_from_url
from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.linkedin import (
    LinkedInAdapter,
    is_authwall,
    normalize_linkedin_job_url,
    parse_detail,
    parse_search_cards,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


SEARCH_HTML = load("linkedin_search.html")
DETAIL_HTML = load("linkedin_detail.html")
AUTHWALL_HTML = load("linkedin_authwall.html")
GENERIC_HTML = load("generic_job_jsonld.html")


# ------------------------------------------------------------------ parsing

def test_normalize_linkedin_job_url_strips_tracking():
    url = (
        "https://tr.linkedin.com/jobs/view/production-intern-at-the-magnum-ice-cream-company-4492697923"
        "?position=1&pageNum=0&refId=abc&trk=public_jobs_jserp-result_search-card"
    )
    assert normalize_linkedin_job_url(url) == (
        "https://tr.linkedin.com/jobs/view/"
        "production-intern-at-the-magnum-ice-cream-company-4492697923/"
    )


def test_parse_search_cards_from_fixture():
    cards = parse_search_cards(SEARCH_HTML)
    assert len(cards) == 2
    first = cards[0]
    assert first.title == "Production Intern"
    assert first.company == "The Magnum Ice Cream Company"
    assert "Corlu" in first.location
    assert first.posted_date == "2026-12-01"
    assert first.url.endswith("/production-intern-at-the-magnum-ice-cream-company-4492697923/")
    assert "trk=" not in first.url


def test_parse_search_cards_authwall_raises():
    assert is_authwall(AUTHWALL_HTML, "https://www.linkedin.com/jobs/search")
    with pytest.raises(SourceError, match="authwall"):
        parse_search_cards(AUTHWALL_HTML)


def test_parse_detail_from_fixture():
    listing = parse_detail(
        DETAIL_HTML,
        "https://tr.linkedin.com/jobs/view/production-intern-at-the-magnum-ice-cream-company-4492697923",
    )
    assert listing is not None
    assert listing.title == "Production Intern"
    assert listing.company == "The Magnum Ice Cream Company"
    assert "Corlu" in listing.location
    assert "Mechanical Engineering student" in listing.description
    assert listing.employment_type == "Internship"
    assert listing.contact_email == "hr@example.com"
    assert listing.contact_phone == "+90 532 111 22 33"
    assert listing.url.endswith("/production-intern-at-the-magnum-ice-cream-company-4492697923/")


def test_parse_detail_authwall_raises():
    with pytest.raises(SourceError, match="authwall"):
        parse_detail(AUTHWALL_HTML, "https://www.linkedin.com/jobs/view/x-1/")


# ------------------------------------------------------------------ adapter

def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0,
        delay_max=0,
        sleep=lambda _s: None,
        transport=httpx.MockTransport(handler),
        max_attempts=2,
    )


def test_adapter_search_parses_public_cards_and_details():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://www.linkedin.com/jobs/search"):
            assert request.url.params["keywords"] == "staj"
            assert request.url.params["location"] == "Turkey"
            return httpx.Response(200, text=SEARCH_HTML)
        if "production-intern-at-the-magnum-ice-cream-company-4492697923" in url:
            return httpx.Response(200, text=DETAIL_HTML)
        if "long-term-intern" in url:
            return httpx.Response(429, text="rate limited")
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = LinkedInAdapter(_make_http(handler), log=lambda msg, level="info": logs.append((level, msg)))
    listings = adapter.search(["staj"], ["Turkey"])

    assert len(listings) == 2
    first = next(item for item in listings if "magnum" in item.url)
    assert first.title == "Production Intern"
    assert first.company == "The Magnum Ice Cream Company"
    assert first.description
    assert first.contact_email == "hr@example.com"

    second = next(item for item in listings if "long-term-intern" in item.url)
    assert second.title.startswith("Long Term Intern")
    assert second.company == "Akçansa"
    assert second.description == ""  # detail fetch failed -> card fallback
    assert any("detail fetch failed" in msg for _, msg in logs)


def test_adapter_search_blocked_raises_clear_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, text="too many requests")

    adapter = LinkedInAdapter(_make_http(handler), log=lambda *_a, **_k: None)
    with pytest.raises(SourceError, match="blocked or unavailable"):
        adapter.search(["staj"], ["Turkey"])


def test_adapter_search_authwall_raises_clear_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=AUTHWALL_HTML)

    adapter = LinkedInAdapter(_make_http(handler), log=lambda *_a, **_k: None)
    with pytest.raises(SourceError, match="blocked or unavailable|authwall"):
        adapter.search(["staj"], ["Turkey"])


def test_adapter_stops_detail_fetches_after_first_429():
    """First 429 on a detail page -> no further /jobs/view/ requests that run."""
    detail_hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://www.linkedin.com/jobs/search"):
            return httpx.Response(200, text=SEARCH_HTML)
        if "/jobs/view/" in url:
            detail_hits.append(url)
            return httpx.Response(429, text="too many requests")
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = LinkedInAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["staj"], ["Turkey"])

    # Both cards still come back (card-only data) ...
    assert len(listings) == 2
    assert all(item.title for item in listings)
    # ... but only ONE card's detail URL was ever requested (the 429 may be
    # retried internally by HttpClient, so count distinct URLs, not hits).
    assert len(set(detail_hits)) == 1, f"detail fetches were not stopped: {detail_hits}"
    assert any("detail fetching stopped for the rest of this run" in m for _, m in logs)


def test_adapter_stops_detail_fetches_after_authwall_page():
    """An authwall/checkpoint page on a detail stops detail fetching too."""
    detail_hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://www.linkedin.com/jobs/search"):
            return httpx.Response(200, text=SEARCH_HTML)
        if "/jobs/view/" in url:
            detail_hits.append(url)
            return httpx.Response(200, text=AUTHWALL_HTML)
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = LinkedInAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["staj"], ["Turkey"])

    assert len(listings) == 2
    assert len(set(detail_hits)) == 1, f"detail fetches were not stopped: {detail_hits}"
    assert any("detail blocked" in m for _, m in logs)
    assert any("detail fetching stopped for the rest of this run" in m for _, m in logs)


# ----------------------------------------------------------- add-by-URL

def test_import_linkedin_url_parses_and_normalizes():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=DETAIL_HTML)

    imported = fetch_listing_from_url(
        "https://tr.linkedin.com/jobs/view/production-intern-at-the-magnum-ice-cream-company-4492697923?trk=foo",
        transport=httpx.MockTransport(handler),
    )
    assert imported.source == "linkedin"
    assert imported.listing.title == "Production Intern"
    assert imported.listing.company == "The Magnum Ice Cream Company"
    assert imported.listing.url.endswith("-4492697923/")
    assert "trk=" not in imported.listing.url
    assert imported.listing.contact_email == "hr@example.com"


def test_import_generic_jsonld_url():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=GENERIC_HTML)

    imported = fetch_listing_from_url(
        "https://careers.example.com/jobs/me-intern",
        transport=httpx.MockTransport(handler),
    )
    assert imported.source == "manual"
    assert imported.listing.title == "Mechanical Engineering Intern"
    assert imported.listing.company == "ACME Makina"
    assert imported.listing.location == "Bursa, TR"
    assert imported.listing.posted_date == "2026-12-01"
    assert imported.listing.employment_type == "INTERN"
    assert imported.listing.contact_email == "jobs@example.com"
    assert imported.listing.company_url == "https://example.com"
    assert imported.listing.description


def test_import_linkedin_authwall_returns_clear_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=AUTHWALL_HTML)

    with pytest.raises(ImportURLError, match="authwall|login|CAPTCHA"):
        fetch_listing_from_url(
            "https://www.linkedin.com/jobs/view/123456/",
            transport=httpx.MockTransport(handler),
        )


def test_import_blocked_http_returns_clear_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    with pytest.raises(ImportURLError, match="could not be fetched|blocking"):
        fetch_listing_from_url(
            "https://careers.example.com/jobs/1",
            transport=httpx.MockTransport(handler),
        )


def test_import_invalid_url_rejected():
    with pytest.raises(ImportURLError, match="valid http"):
        fetch_listing_from_url("not-a-url")


def test_import_unparseable_page_returns_clear_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><head></head><body>nothing here</body></html>")

    with pytest.raises(ImportURLError, match="Could not extract job data"):
        fetch_listing_from_url("https://example.com/no-job", transport=httpx.MockTransport(handler))


# ----------------------------------------------------------- API/UI integration

def test_api_import_url_upserts_listing(client, monkeypatch):
    from internhunt import import_url as import_url_module
    from internhunt.sources.base import Listing

    def fake_fetch(url: str, **_kwargs):
        return import_url_module.ImportedListing(
            listing=Listing(
                title="Mechanical Engineering Intern",
                company="ACME",
                location="Bursa",
                url="https://careers.example.com/jobs/1",
                apply_url="https://careers.example.com/jobs/1",
                description="desc",
            ),
            source="manual",
        )

    monkeypatch.setattr("internhunt.api.fetch_listing_from_url", fake_fetch)
    resp = client.post("/api/listings/import-url", json={"url": "https://careers.example.com/jobs/1"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["created"] is True
    assert data["source"] == "manual"
    assert data["listing"]["title"] == "Mechanical Engineering Intern"
    assert data["listing"]["url"] == "https://careers.example.com/jobs/1"

    resp2 = client.post("/api/listings/import-url", json={"url": "https://careers.example.com/jobs/1"})
    assert resp2.status_code == 200
    assert resp2.json()["created"] is False


def test_api_import_url_bad_url_returns_422(client, monkeypatch):
    from internhunt.import_url import ImportURLError

    def boom(url: str, **_kwargs):
        raise ImportURLError("blocked")

    monkeypatch.setattr("internhunt.api.fetch_listing_from_url", boom)
    resp = client.post("/api/listings/import-url", json={"url": "https://www.linkedin.com/jobs/view/1/"})
    assert resp.status_code == 422
    assert "blocked" in resp.json()["detail"]


def test_ui_import_url_form_returns_partial(client, monkeypatch):
    from internhunt import import_url as import_url_module
    from internhunt.sources.base import Listing

    def fake_fetch(url: str, **_kwargs):
        return import_url_module.ImportedListing(
            listing=Listing(
                title="UI Import Job",
                company="ACME",
                location="Istanbul",
                url="https://careers.example.com/jobs/ui-1",
                apply_url="https://careers.example.com/jobs/ui-1",
            ),
            source="manual",
        )

    import internhunt.app as appmod
    monkeypatch.setattr(appmod, "fetch_listing_from_url", fake_fetch)
    resp = client.post("/listings/import-url", data={"url": "https://careers.example.com/jobs/ui-1"})
    assert resp.status_code == 200
    assert "Ilan eklendi" in resp.text or "birlestirildi" in resp.text
    assert "/listings/" in resp.text
