"""Add-listing-by-URL fallback.

Fetches a single pasted job URL and turns it into a Listing without inventing
missing fields. Used by both the JSON API and the UI form.

Supported:
- LinkedIn public job URLs (/jobs/view/...) via linkedin.parse_detail
- Generic job pages via JSON-LD JobPosting + OpenGraph/meta fallbacks

Never logs in, never bypasses CAPTCHA/auth walls, never runs Playwright.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import urlsplit

from internhunt.db import Database
from internhunt.scrape import upsert_listing
from internhunt.sources.base import HttpClient, Listing, SourceError
from internhunt.sources.linkedin import (
    is_authwall as linkedin_authwall,
    is_linkedin_job_url,
    normalize_linkedin_job_url,
    parse_detail as parse_linkedin_detail,
)
from internhunt.sources.parsing import (
    extract_contacts,
    find_job_posting,
    html_to_text,
    posting_company,
    posting_employment_type,
    posting_location,
)

_OG_RE = re.compile(
    r'<meta[^>]+property="og:([^"]+)"[^>]+content="([^"]*)"', re.I
)
_META_NAME_RE = re.compile(
    r'<meta[^>]+name="([^"]+)"[^>]+content="([^"]*)"', re.I
)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_CANONICAL_RE = re.compile(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"', re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


class ImportURLError(ValueError):
    """User-facing URL import error."""


@dataclass(slots=True)
class ImportedListing:
    listing: Listing
    source: str


def _clean(raw: str) -> str:
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub("", raw or ""))).strip()


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise ImportURLError("URL is required")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ImportURLError("Enter a valid http(s) URL")
    return raw


def _meta_map(html: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in _OG_RE.findall(html):
        out[f"og:{key.lower()}"] = unescape(value).strip()
    for key, value in _META_NAME_RE.findall(html):
        out[key.lower()] = unescape(value).strip()
    return out


def _posting_place(job: dict) -> str:
    """Location text; sites also send a list of places or a plain-text address."""
    place = job.get("jobLocation")
    if isinstance(place, list):
        place = place[0] if place else None
    if isinstance(place, dict) and isinstance(place.get("address"), str):
        return place["address"].strip()
    return posting_location({"jobLocation": place})


def _parse_generic(html: str, page_url: str) -> Listing | None:
    meta = _meta_map(html)
    job = find_job_posting(html, entity_encoded=True) or {}

    title = str(job.get("title") or "").strip()
    company, company_url = posting_company(job)
    raw_description = job.get("description")
    description = html_to_text(raw_description) if isinstance(raw_description, str) else ""
    posted_date = job.get("datePosted") or None
    deadline = job.get("validThrough") or None

    if not title:
        title = meta.get("og:title") or meta.get("twitter:title") or ""
    if not title:
        m = _TITLE_RE.search(html)
        if m:
            title = _clean(m.group(1))
    if not title:
        m = _H1_RE.search(html)
        if m:
            title = _clean(m.group(1))
    # Trim common site suffixes lightly.
    title = re.sub(r"\s*[|\-–—]\s*[^|\-–—]{2,40}$", "", title).strip() if title else title

    if not description:
        description = meta.get("og:description") or meta.get("description") or ""
        description = _clean(description)
    if not company:
        company = meta.get("og:site_name") or ""

    canon = ""
    mcanon = _CANONICAL_RE.search(html)
    if mcanon:
        canon = mcanon.group(1).strip()
    url = canon or meta.get("og:url") or page_url

    # Contacts only from actual extracted description text (not whole page).
    contact_email, contact_phone = extract_contacts(description)

    if not title:
        return None

    return Listing(
        title=title,
        company=company,
        location=_posting_place(job),
        url=url,
        apply_url=url,
        posted_date=posted_date if isinstance(posted_date, str) else None,
        deadline=deadline if isinstance(deadline, str) else None,
        employment_type=posting_employment_type(job),
        description=description,
        contact_email=contact_email,
        contact_phone=contact_phone,
        company_url=company_url,
    )


def store_imported(db: Database, imported: ImportedListing) -> tuple[dict, bool]:
    """Save an imported listing. Returns (stored listing, whether it is new)."""
    item = imported.listing
    existing = db.get_listing_by_url(item.url) or db.get_listing_by_dedupe(
        item.company, item.title, item.location
    )
    listing = db.get_listing(upsert_listing(db, item, imported.source))
    assert listing is not None  # stored just above; listings are never deleted
    return listing, existing is None


def fetch_listing_from_url(
    url: str,
    *,
    timeout: float = 20.0,
    transport=None,
    sleep=None,
) -> ImportedListing:
    """Fetch one URL and parse it into a Listing (no DB writes)."""
    normalized = normalize_url(url)
    http = HttpClient(
        0.0,
        0.0,
        sleep=sleep or (lambda _s: None),
        transport=transport,
        timeout=timeout,
        max_attempts=2,
    )
    try:
        try:
            response = http.get(normalized)
        except SourceError as exc:
            msg = str(exc)
            if "HTTP 403" in msg or "HTTP 429" in msg or "HTTP 999" in msg:
                raise ImportURLError(
                    f"URL could not be fetched ({msg}). The site may be blocking automated access; "
                    "no CAPTCHA/login bypass is attempted."
                ) from exc
            raise ImportURLError(f"URL could not be fetched: {msg}") from exc

        html = response.text or ""
        final_url = str(response.url)

        if is_linkedin_job_url(normalized) or is_linkedin_job_url(final_url):
            if linkedin_authwall(html, final_url):
                raise ImportURLError(
                    "LinkedIn returned an authwall/checkpoint/login page. "
                    "No login or CAPTCHA bypass is attempted. "
                    "Open the URL in your browser and try again later, or paste a different public URL."
                )
            listing = parse_linkedin_detail(html, final_url)
            if listing is None:
                raise ImportURLError(
                    "LinkedIn page could not be parsed (no public job data found). "
                    "The page may require login or the structure changed."
                )
            # Ensure URL is normalized public URL.
            listing.url = normalize_linkedin_job_url(listing.url or final_url)
            listing.apply_url = listing.apply_url or listing.url
            return ImportedListing(listing=listing, source="linkedin")

        listing = _parse_generic(html, final_url)
        if listing is None:
            raise ImportURLError(
                "Could not extract job data from this URL. "
                "Supported: LinkedIn public job URLs and pages with JobPosting JSON-LD/OpenGraph metadata."
            )
        return ImportedListing(listing=listing, source="manual")
    finally:
        http.close()
