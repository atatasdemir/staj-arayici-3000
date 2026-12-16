"""LinkedIn parsing/import tests - saved HTML fixtures only, never live requests."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.import_url import ImportURLError, fetch_listing_from_url
from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.linkedin import (
    LinkedInAdapter,
    build_location_param,
    has_internship_signal,
    is_authwall,
    location_ok,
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
            # Configured cities are scoped to Türkiye; f_E=1 = Internship.
            assert request.url.params["location"] in {
                "İstanbul, Türkiye",
                "Tekirdağ, Türkiye",
            }
            assert request.url.params["f_E"] == "1"
            return httpx.Response(200, text=SEARCH_HTML)
        if "production-intern-at-the-magnum-ice-cream-company-4492697923" in url:
            return httpx.Response(200, text=DETAIL_HTML)
        if "long-term-intern" in url:
            return httpx.Response(429, text="rate limited")
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = LinkedInAdapter(_make_http(handler), log=lambda msg, level="info": logs.append((level, msg)))
    listings = adapter.search(["staj"], ["İstanbul", "Tekirdağ"])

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
    listings = adapter.search(["staj"], ["İstanbul", "Tekirdağ"])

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
    listings = adapter.search(["staj"], ["İstanbul", "Tekirdağ"])

    assert len(listings) == 2
    assert len(set(detail_hits)) == 1, f"detail fetches were not stopped: {detail_hits}"
    assert any("detail blocked" in m for _, m in logs)
    assert any("detail fetching stopped for the rest of this run" in m for _, m in logs)


# ------------------------------------------------------ strict post-filters

def _mk_search_html(cards: list[tuple[str, str, str]]) -> str:
    """Build a minimal public-search page: (title, company, location) cards."""
    parts = ["<html><body><ul>"]
    for i, (title, company, location) in enumerate(cards):
        parts.append(
            f'<li><div class="base-search-card" data-entity-urn="urn:li:jobPosting:{4500000000 + i}">'
            f'<a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/'
            f'test-job-{i}-{4500000000 + i}/"></a>'
            f'<div class="base-search-card__info">'
            f'<h3 class="base-search-card__title">{title}</h3>'
            f'<h4 class="base-search-card__subtitle"><a href="#">{company}</a></h4>'
            f'<span class="job-search-card__location">{location}</span>'
            f'<time datetime="2026-12-01"></time>'
            f"</div></div></li>"
        )
    parts.append("</ul></body></html>")
    return "".join(parts)


def test_location_ok_matrix():
    cities = ["İstanbul", "Kocaeli"]
    # Inside the configured cities (ASCII + Turkish spellings) ...
    assert location_ok("İstanbul, Türkiye", cities)
    assert location_ok("Istanbul, Türkiye", cities)
    assert location_ok("Bayrampaşa, İstanbul, Türkiye", cities)
    assert location_ok("İzmit, Kocaeli, Türkiye", cities)
    # ... country-level / remote-TR cannot disprove the cities ...
    assert location_ok("Türkiye", cities)
    assert location_ok("Uzaktan, Türkiye", cities)
    assert location_ok("", cities)
    # ... out-of-config Turkish city is still rejected ...
    assert not location_ok("Bursa, Türkiye", cities)
    # ... and every US/foreign shape is rejected.
    assert not location_ok("Columbus, Ohio, Birleşik Devletler", cities)
    assert not location_ok("San Diego, Kaliforniya, Birleşik Devletler", cities)
    assert not location_ok("United States", cities)
    assert not location_ok("Almanya", cities)
    # Foreign locations are rejected even with no city configured.
    assert not location_ok("United States", [])


def test_title_internship_signal_matrix():
    assert has_internship_signal("Production Intern")
    assert has_internship_signal("Stajyer Mühendis")
    assert has_internship_signal("Aday Mühendis")
    assert has_internship_signal("Working Student - Mechanical")
    assert has_internship_signal("Co-op Student")
    assert has_internship_signal("Yetenek Programı - Üretim")
    # Full-time roles seen in the live flood must NOT pass.
    assert not has_internship_signal("Tesis Müdürü")
    assert not has_internship_signal("Parts Production Manager")
    assert not has_internship_signal("Assembly Production Engineer")
    assert not has_internship_signal("Senior Application Sales Engineer")
    assert not has_internship_signal("")


def test_build_location_param_scopes_to_turkey():
    assert build_location_param("Kocaeli") == "Kocaeli, Türkiye"
    assert build_location_param("İstanbul") == "İstanbul, Türkiye"
    # Already country-scoped values pass through unchanged.
    assert build_location_param("Turkey") == "Turkey"
    assert build_location_param("Türkiye") == "Türkiye"
    assert build_location_param("") == ""


def test_search_rejects_fulltime_and_foreign_cards():
    """Adapter-level: only in-city Turkish internships survive both filters."""
    cards = [
        ("Production Intern", "ACME", "Istanbul, Türkiye"),                 # keep
        ("Stajyer", "KOCA", "İzmit, Kocaeli, Türkiye"),                     # keep
        ("Tesis Müdürü", "FAB", "Kocaeli, Türkiye"),                        # drop: full-time
        ("Parts Production Manager", "FAB", "Gebze, Kocaeli, Türkiye"),     # drop: full-time
        ("Stajyer", "BUR", "Bursa, Türkiye"),                               # drop: out-of-city
        (
            "Working Student",
            "US Co",
            "Columbus, Ohio, Birleşik Devletler",
        ),                                                                  # drop: US
        ("Intern", "US Co", "San Diego, Kaliforniya, Birleşik Devletler"),   # drop: US
        ("Long Term Intern", "US Co", "United States"),                      # drop: US
    ]
    search_html = _mk_search_html(cards)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://www.linkedin.com/jobs/search"):
            return httpx.Response(200, text=search_html)
        # Detail fetches are not needed by the filters; answer 404 so the
        # adapter falls back to card data (and proves pre-filtering ran).
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = LinkedInAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["staj"], ["İstanbul", "Kocaeli"])

    kept = sorted(item.title for item in listings)
    assert kept == ["Production Intern", "Stajyer"]
    # Both rejection reasons are logged.
    assert any("without an internship signal" in m for _, m in logs)
    assert any("outside the configured cities" in m for _, m in logs)


def test_search_all_filtered_returns_empty_not_error():
    """Cards parsed but every one filtered out -> empty result with a warning."""
    search_html = _mk_search_html(
        [
            ("Tesis Müdürü", "FAB", "Kocaeli, Türkiye"),
            ("Intern", "US Co", "United States"),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith("https://www.linkedin.com/jobs/search"):
            return httpx.Response(200, text=search_html)
        return httpx.Response(404, text="not found")

    logs: list[tuple[str, str]] = []
    adapter = LinkedInAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg))
    )
    listings = adapter.search(["staj"], ["İstanbul"])
    assert listings == []
    assert any("0 listings after filtering" in m for _, m in logs)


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


# ------------------------------- "intern" is a whole word, not a substring


@pytest.mark.parametrize("title", ["International Sales Manager", "Internal Audit Specialist"])
def test_intern_substring_is_not_an_internship_signal(title):
    from internhunt.sources.linkedin import has_internship_signal

    assert not has_internship_signal(title)


@pytest.mark.parametrize("title", ["Intern", "Internship"])
def test_intern_word_is_an_internship_signal(title):
    from internhunt.sources.linkedin import has_internship_signal

    assert has_internship_signal(title)
