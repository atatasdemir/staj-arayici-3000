"""Add-by-URL: what is accepted, and what it does to a listing already stored."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.db import Database, utcnow
from internhunt.import_url import (
    ImportedListing,
    ImportURLError,
    fetch_listing_from_url,
    store_imported,
)
from internhunt.scrape import expire_missing, upsert_listing
from internhunt.sources.base import Listing

FIXTURES = Path(__file__).parent / "fixtures"


def _fetch(url: str, body: str | bytes, **response):
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        content = body.encode("utf-8") if isinstance(body, str) else body
        return httpx.Response(200, content=content, **response)

    imported = fetch_listing_from_url(url, transport=httpx.MockTransport(handler))
    return imported.listing, imported.source, requested


def _page(title: str, head: str = "") -> str:
    return f"<html><head><title>{title}</title>{head}</head><body><p>x</p></body></html>"


def _posting(title: str) -> str:
    return _page(
        "x",
        '<script type="application/ld+json">{"@type": "JobPosting", "title": "%s"}</script>' % title,
    )


# ------------------------------------------------------------------- titles


@pytest.mark.parametrize(
    "title", ["Yaz Stajı 2027 - Makine Mühendisliği", "Ar-Ge Stajyeri", "Long-Term Intern"]
)
def test_exact_title_is_never_cut(title):
    listing, _, _ = _fetch("https://firma.example/is/1", _posting(title))
    assert listing.title == title


@pytest.mark.parametrize(
    ("page_title", "expected"),
    [
        ("Yaz Stajı - Üretim | Firma Kariyer", "Yaz Stajı - Üretim"),
        ("Yaz Stajı - Üretim", "Yaz Stajı - Üretim"),
        ("Üretim Stajyeri - firma.example", "Üretim Stajyeri"),
    ],
)
def test_only_the_site_name_is_cut_from_a_page_title(page_title, expected):
    head = '<meta content="Firma Kariyer" property="og:site_name">'
    listing, _, _ = _fetch("https://firma.example/is/1", _page(page_title, head))
    assert listing.title == expected


def test_encoding_named_only_in_a_meta_tag():
    html = '<html><head><meta charset="windows-1254"><title>Makine Mühendisliği Stajı</title></head></html>'
    listing, _, _ = _fetch("https://firma.example/is/1", html.encode("cp1254"))
    assert listing.title == "Makine Mühendisliği Stajı"


# --------------------------------------------------------- pages that are no job


@pytest.mark.parametrize("title", ["Just a moment...", "Giriş Yap", "Hakkımızda"])
def test_page_without_an_internship_is_refused(title):
    with pytest.raises(ImportURLError, match="staj ilanı bulunamadı"):
        _fetch("https://firma.example/", _page(title))


@pytest.mark.parametrize(
    ("url", "fixture"),
    [
        ("https://www.kariyer.net/is-ilanlari?kw=staj", "kariyernet_search.html"),
        ("https://www.youthall.com/en/jobs/", "youthall_search.html"),
        ("https://anbeankampus.co/ilanlar/staj-ilanlari/", "anbean_staj_list.html"),
        ("https://talentpickup.co/anadolu-isuzu/ilanlar", "youthside_search.html"),
    ],
)
def test_search_pages_of_known_sites_are_refused(url, fixture):
    with pytest.raises(ImportURLError, match="ilanın kendi linkini"):
        _fetch(url, (FIXTURES / fixture).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "url", ["", "ftp://x/y", "https://[abc", "https://firma.example:abc/x", "javascript:alert(1)"]
)
def test_unusable_links_get_a_message(url):
    with pytest.raises(ImportURLError):
        fetch_listing_from_url(url)


# --------------------------------------------------------------------- LinkedIn


@pytest.mark.parametrize("path", ["jobs/collections/recommended/", "jobs/search/"])
def test_link_from_a_linkedin_job_list_opens_that_job(path):
    html = (FIXTURES / "linkedin_detail.html").read_text(encoding="utf-8")
    listing, source, requested = _fetch(
        f"https://www.linkedin.com/{path}?currentJobId=4492697923&start=5", html
    )
    assert requested == ["https://www.linkedin.com/jobs/view/4492697923/"]
    assert (listing.title, source) == ("Production Intern", "linkedin")


def test_other_linkedin_pages_are_not_stored():
    with pytest.raises(ImportURLError, match="LinkedIn"):
        _fetch("https://www.linkedin.com/feed/", _page("LinkedIn Login, Sign in, staj"))


# ------------------------------------------------------------------ known sites


@pytest.mark.parametrize(
    ("url", "fixture"),
    [
        ("https://www.kariyer.net/is-ilani/x-4567", "kariyernet_detail.html"),
        ("https://www.eleman.net/is-ilani/x-i1", "eleman_detail.html"),
        ("https://kampusum.co/is-ilani/x-1", "kampusum_detail.html"),
        ("https://anbeankampus.co/firma/x-staj/", "anbean_detail.html"),
        ("https://www.youthall.com/en/firma/x_16/", "youthall_detail.html"),
        ("https://talentpickup.co/anadolu-isuzu/ilanlar/x", "youthside_detail.html"),
    ],
)
def test_known_sites_are_read_with_their_own_parser(url, fixture):
    html = (FIXTURES / fixture).read_text(encoding="utf-8")
    listing, source, _ = _fetch(f"{url}?utm_source=x", html)
    assert listing.title and listing.company and listing.description
    assert "utm_source" not in listing.url
    assert listing.apply_url.startswith("https://")
    assert source == "manual"


# ----------------------------------------------------------------- canonical link


@pytest.mark.parametrize(
    ("href", "expected"),
    [
        ("/ilan/55", "https://firma.example/ilan/55"),
        ("javascript:alert(1)", "https://firma.example/is/1"),
        ("https://firma.example/", "https://firma.example/is/1"),
        ("https://[abc", "https://firma.example/is/1"),
    ],
)
def test_canonical_link_is_absolute_and_usable(href, expected):
    page = _page("Üretim Stajyeri", f'<link rel="canonical" href="{href}">')
    listing, _, _ = _fetch("https://firma.example/is/1", page)
    assert listing.url == listing.apply_url == expected


# -------------------------------------------------------------------- storing


@pytest.fixture
def db(tmp_path) -> Database:
    database = Database(tmp_path / "test.db")
    database.init()
    return database


def test_import_only_fills_the_gaps_of_a_stored_listing(db):
    url = "https://www.kariyer.net/is-ilani/x-1"
    upsert_listing(db, Listing(title="Üretim Stajyeri", company="Firma", location="Kocaeli", url=url), "kariyernet")
    pasted = Listing(title="Firma Üretim Stajyeri İş İlanı", url=url, description="Uzun metin", deadline="2027-01-05")

    stored, created = store_imported(db, ImportedListing(pasted, "manual"))

    assert not created
    assert (stored["title"], stored["location"]) == ("Üretim Stajyeri", "Kocaeli")
    assert (stored["description"], stored["deadline"]) == ("Uzun metin", "2027-01-05")
    assert stored["sources"] == ["kariyernet"]  # so it can still expire


def test_pasted_listing_expires_only_once_a_source_has_found_it(db):
    item = Listing(title="Üretim Stajyeri", company="Firma", url="https://www.eleman.net/is-ilani/x-i1")
    stored, _ = store_imported(db, ImportedListing(item, "manual"))
    later = "2999-01-01T00:00:00+00:00"

    expire_missing(db, set(), {"eleman"}, later)
    assert db.get_listing(stored["id"])["status"] == "new"

    upsert_listing(db, item, "eleman")
    assert utcnow() < later
    expire_missing(db, set(), {"eleman"}, later)
    assert db.get_listing(stored["id"])["status"] == "expired"
