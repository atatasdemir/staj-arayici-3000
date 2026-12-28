"""Add-listing-by-URL fallback.

Fetches a single pasted job URL and turns it into a Listing without inventing
missing fields. Used by both the JSON API and the UI form.

Supported:
- LinkedIn public job URLs, also when copied from a job list (`?currentJobId=N`)
- job pages of the sites the app scrapes, read with that site's own parser
- other job pages via JSON-LD JobPosting, or OpenGraph/meta when they name an
  internship

Never logs in, never bypasses CAPTCHA/auth walls, never runs Playwright.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, is_dataclass, replace
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from internhunt.db import Database
from internhunt.scrape import upsert_listing
from internhunt.sources import (
    anbean,
    eleman,
    kampusum,
    kariyernet,
    linkedin,
    youthall,
    youthside,
)
from internhunt.sources.base import (
    HttpClient,
    HttpStatusError,
    Listing,
    SourceError,
    has_internship_signal,
)
from internhunt.sources.parsing import (
    extract_contacts,
    find_job_posting,
    html_to_text,
    node_text,
    posting_company,
    posting_employment_type,
    posting_location,
)
from internhunt.text import fold

# Refusals, not failures: retrying or working around them is not an option.
_BLOCK_STATUSES = frozenset({401, 403, 429, 999})

# host (without www.) -> (what a job page's path looks like, the adapter's parser).
_SITE_PARSERS: dict[str, tuple[str, Callable]] = {
    "kariyer.net": (r"/is-ilani/.", kariyernet.parse_detail),
    "eleman.net": (r"/is-ilani/.", eleman.parse_detail),
    "kampusum.co": (r"/is-ilani/.", kampusum.parse_detail),
    "anbeankampus.co": (r"/(?!ilanlar/)[^/]+/[^/]+", anbean.parse_detail),
    "youthall.com": (r"/(?:(?:tr|en)/)?(?!(?:jobs|tr|en)/)[^/]+/[^/]+", youthall.parse_detail),
    "talentpickup.co": (r"/[^/]+/ilanlar/.", youthside.parse_detail),
}

# "Job title | Site": what follows the last separator that has spaces around it.
_TITLE_SUFFIX_RE = re.compile(r"^(.*\S)\s+[|\-–—]\s+(\S.*)$", re.S)


class ImportURLError(ValueError):
    """User-facing URL import error."""


@dataclass(slots=True)
class ImportedListing:
    listing: Listing
    source: str


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise ImportURLError("Bir ilan linki yapıştır.")
    try:
        parts = urlsplit(raw)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname)
        parts.port  # raises for "https://site:abc/"
    except ValueError:
        valid = False
    if not valid:
        raise ImportURLError("Geçerli bir link değil. http:// veya https:// ile başlamalı.")
    return raw


def _is_linkedin(url: str) -> bool:
    host = _host(url)
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def _linkedin_job_page(url: str) -> str:
    """The public page of the job that is open in a LinkedIn job list."""
    match = re.search(r"[?&]currentJobId=(\d+)", url)
    if match and not linkedin.is_linkedin_job_url(url):
        return f"{linkedin.BASE_URL}/jobs/view/{match[1]}/"
    return url


# -------------------------------------------------------------------- parsing


def _parse_linkedin(html: str, page_url: str) -> Listing:
    if linkedin.is_authwall(html, page_url):
        raise ImportURLError(
            "LinkedIn ilan yerine giriş sayfası gösterdi. Uygulama giriş yapmaz; "
            "linki tarayıcında açıp daha sonra tekrar dene."
        )
    is_job = linkedin.is_linkedin_job_url(page_url)
    listing = linkedin.parse_detail(html, page_url) if is_job else None
    if listing is None:
        raise ImportURLError(
            "LinkedIn sayfasında ilan bulunamadı. İlanın kendi linkini "
            "(linkedin.com/jobs/view/...) yapıştır; ilan kapanmış da olabilir."
        )
    listing.url = linkedin.normalize_linkedin_job_url(listing.url or page_url)
    listing.apply_url = listing.apply_url or listing.url
    return listing


def _parse_known_site(html: str, page_url: str) -> Listing | None:
    """The listing as the site's own adapter reads it; None for other sites."""
    known = _SITE_PARSERS.get(_host(page_url))
    if known is None:
        return None
    path_pattern, parse_detail = known
    # The adapters store job links without tracking parameters.
    url = page_url.partition("#")[0].partition("?")[0]
    detail = parse_detail(html, url) if re.match(path_pattern, urlsplit(url).path) else None
    if detail is None:
        raise ImportURLError(
            "Bu sayfada ilan bulunamadı. Arama sayfasını değil, ilanın kendi linkini yapıştır."
        )
    if isinstance(detail, Listing):
        return detail
    # Some parsers return only the fields that their search cards do not have.
    fields = asdict(detail) if is_dataclass(detail) else dict(detail)
    fields["posted_date"] = fields["posted_date"] or None
    fields["deadline"] = fields["deadline"] or None
    fields["apply_url"] = fields["apply_url"] or url
    return Listing(**fields, url=url) if fields["title"] else None


def _meta_map(soup: BeautifulSoup) -> dict[str, str]:
    out: dict[str, str] = {}
    for tag in soup.find_all("meta"):
        key = tag.get("property") or tag.get("name")
        if key and tag.get("content"):
            out.setdefault(key.lower(), " ".join(tag["content"].split()))
    return out


def _posting_place(job: dict) -> str:
    """Location text; sites also send a list of places or a plain-text address."""
    place = job.get("jobLocation")
    if isinstance(place, list):
        place = place[0] if place else None
    if isinstance(place, dict) and isinstance(place.get("address"), str):
        return place["address"].strip()
    return posting_location({"jobLocation": place})


def _without_site_name(title: str, names: set[str]) -> str:
    """"Yaz Stajı - Üretim | Firma Kariyer" -> without the last part, if it is one of `names`."""
    match = _TITLE_SUFFIX_RE.match(title)
    return match[1] if match and fold(match[2]) in names else title


def _page_link(soup: BeautifulSoup, meta: dict[str, str], page_url: str) -> str:
    """The page's own canonical link, unless it is unusable or just the home page."""
    tag = soup.find("link", rel="canonical")
    raw = (tag.get("href") if tag else "") or meta.get("og:url") or ""
    try:
        parts = urlsplit(url := urljoin(page_url, raw.strip()))
    except ValueError:
        return page_url
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return page_url
    if parts.path in ("", "/") and not parts.query:
        return page_url
    return url


def _parse_generic(html: str, page_url: str) -> Listing | None:
    soup = BeautifulSoup(html, "html.parser")
    meta = _meta_map(soup)
    job = find_job_posting(html, entity_encoded=True) or {}

    company, company_url = posting_company(job)
    raw_description = job.get("description")
    description = html_to_text(raw_description) if isinstance(raw_description, str) else ""
    description = description or meta.get("og:description") or meta.get("description") or ""

    # A JobPosting title is exact; the others often end with the site's name.
    title = str(job.get("title") or "").strip()
    if not title:
        site = meta.get("og:site_name", "")
        host = _host(page_url)
        names = {fold(name) for name in (site, company, host, host.split(".")[0]) if name}
        title = meta.get("og:title") or meta.get("twitter:title")
        title = title or node_text(soup.title) or node_text(soup.h1)
        title = _without_site_name(title, names)
        # Any page has a title: without a JobPosting it must at least say "staj".
        if not has_internship_signal(title, description):
            return None
    if not title:
        return None

    posted_date, deadline = job.get("datePosted"), job.get("validThrough")
    url = _page_link(soup, meta, page_url)
    # Contacts only from actual extracted description text (not whole page).
    contact_email, contact_phone = extract_contacts(description)
    return Listing(
        title=title,
        company=company or meta.get("og:site_name", ""),
        location=_posting_place(job),
        url=url,
        apply_url=url,
        posted_date=posted_date if isinstance(posted_date, str) and posted_date else None,
        deadline=deadline if isinstance(deadline, str) and deadline else None,
        employment_type=posting_employment_type(job),
        description=description,
        contact_email=contact_email,
        contact_phone=contact_phone,
        company_url=company_url,
    )


# ---------------------------------------------------------------- store, fetch


def store_imported(db: Database, imported: ImportedListing) -> tuple[dict, bool]:
    """Save an imported listing. Returns (stored listing, whether it is new).

    A listing that a scrape already stored keeps what it has: the import only
    fills its gaps and refreshes the deadline.
    """
    item, source = imported.listing, imported.source
    existing = db.get_listing_by_url(item.url) or db.get_listing_by_dedupe(
        item.company, item.title, item.location
    )
    if existing is not None:
        kept = {
            name: existing[name]
            for name in asdict(item)
            if name not in ("kind", "deadline") and existing[name]
        }
        item = replace(item, **kept, deadline=item.deadline or existing["deadline"])
        source = existing["sources"][0] if existing["sources"] else source
    listing = db.get_listing(upsert_listing(db, item, source))
    assert listing is not None  # stored just above; listings are never deleted
    return listing, existing is None


def _page_html(response: httpx.Response) -> str:
    """The page as text; old Turkish pages name their encoding only in a <meta> tag."""
    if response.charset_encoding:
        return response.text
    encoding = BeautifulSoup(response.content, "html.parser").original_encoding or "utf-8"
    return response.content.decode(encoding, errors="replace")


def _get_page(http: HttpClient, url: str) -> httpx.Response:
    try:
        return http.get(url)
    except SourceError as exc:
        if isinstance(exc, HttpStatusError) and exc.status_code in _BLOCK_STATUSES:
            raise ImportURLError(
                f"Site sayfayı uygulamaya vermedi (HTTP {exc.status_code}). "
                "Uygulama bu engeli aşmaya çalışmaz; ilanı tarayıcında aç."
            ) from exc
        raise ImportURLError(f"Sayfa açılamadı: {exc}") from exc
    except (httpx.InvalidURL, ValueError) as exc:
        raise ImportURLError(f"Geçerli bir link değil: {exc}") from exc


def fetch_listing_from_url(
    url: str,
    *,
    timeout: float = 20.0,
    transport=None,
    sleep=None,
) -> ImportedListing:
    """Fetch one URL and parse it into a Listing (no DB writes)."""
    page = normalize_url(url)
    if _is_linkedin(page):
        page = _linkedin_job_page(page)
    http = HttpClient(
        0.0,
        0.0,
        sleep=sleep or (lambda _s: None),
        transport=transport,
        timeout=timeout,
        max_attempts=2,
    )
    try:
        response = _get_page(http, page)
    finally:
        http.close()

    html, final_url = _page_html(response), str(response.url)
    if _is_linkedin(page) or _is_linkedin(final_url):
        return ImportedListing(_parse_linkedin(html, final_url), source="linkedin")

    listing = _parse_known_site(html, final_url) or _parse_generic(html, final_url)
    if listing is None:
        raise ImportURLError(
            "Bu sayfada staj ilanı bulunamadı. Arama veya giriş sayfasını değil, "
            "ilanın kendi linkini yapıştır."
        )
    # Not the scraped site's id: the next scrape would close the listing if its
    # own search does not find it, and that is why people paste links.
    return ImportedListing(listing=listing, source="manual")
