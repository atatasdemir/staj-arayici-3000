"""Add-listing-by-URL fallback.

Fetches a single pasted job URL and turns it into a Listing without inventing
missing fields. Used by both the JSON API and the UI form.

Supported:
- LinkedIn public job URLs (/jobs/view/...) via linkedin.parse_detail
- Generic job pages via JSON-LD JobPosting + OpenGraph/meta fallbacks

Never logs in, never bypasses CAPTCHA/auth walls, never runs Playwright.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import urlsplit

from internhunt.sources.base import HttpClient, Listing, SourceError
from internhunt.sources.linkedin import (
    extract_contacts as extract_contacts_text,
    html_to_text,
    is_authwall as linkedin_authwall,
    is_linkedin_job_url,
    normalize_linkedin_job_url,
    parse_detail as parse_linkedin_detail,
)

_JSONLD_RE = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I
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


def _first_jsonld_jobposting(html: str) -> dict | None:
    for block in _JSONLD_RE.findall(html):
        try:
            data = json.loads(unescape(block.strip()))
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        # handle @graph
        expanded: list[dict] = []
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("@graph"), list):
                expanded.extend([g for g in item["@graph"] if isinstance(g, dict)])
            elif isinstance(item, dict):
                expanded.append(item)
        for item in expanded:
            t = item.get("@type")
            types = t if isinstance(t, list) else [t]
            if any(str(x).lower() == "jobposting" for x in types if x):
                return item
    return None


def _parse_generic(html: str, page_url: str) -> Listing | None:
    meta = _meta_map(html)
    job = _first_jsonld_jobposting(html)

    title = ""
    company = ""
    location = ""
    description = ""
    posted_date = None
    deadline = None
    employment_type = ""
    apply_url = ""
    company_url = ""
    contact_email = ""
    contact_phone = ""

    if job:
        title = str(job.get("title") or "").strip()
        org = job.get("hiringOrganization")
        if isinstance(org, dict):
            company = str(org.get("name") or "").strip()
            same = org.get("sameAs")
            if isinstance(same, str):
                company_url = same.strip()
        desc = job.get("description")
        if isinstance(desc, str) and desc.strip():
            description = html_to_text(desc)
        loc = job.get("jobLocation")
        if isinstance(loc, dict):
            addr = loc.get("address")
            if isinstance(addr, dict):
                parts = [
                    addr.get("addressLocality"),
                    addr.get("addressRegion"),
                    addr.get("addressCountry"),
                ]
                location = ", ".join(str(p).strip() for p in parts if p and str(p).strip())
            elif isinstance(addr, str):
                location = addr.strip()
        elif isinstance(loc, list) and loc:
            first = loc[0]
            if isinstance(first, dict):
                addr = first.get("address")
                if isinstance(addr, dict):
                    parts = [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")]
                    location = ", ".join(str(p).strip() for p in parts if p and str(p).strip())
        posted_date = job.get("datePosted") or None
        deadline = job.get("validThrough") or None
        et = job.get("employmentType")
        if isinstance(et, str):
            employment_type = et
        elif isinstance(et, list) and et:
            employment_type = str(et[0])
        apply = job.get("directApply")
        if isinstance(apply, str):
            # directApply is sometimes boolean-ish in schema; ignore non-url
            pass
        # Some pages put apply url elsewhere; avoid guessing.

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
    contact_email, contact_phone = extract_contacts_text(description)

    if not title:
        return None

    return Listing(
        title=title,
        company=company,
        location=location,
        url=url,
        apply_url=apply_url or url,
        posted_date=posted_date if isinstance(posted_date, str) else None,
        deadline=deadline if isinstance(deadline, str) else None,
        employment_type=employment_type,
        description=description,
        contact_email=contact_email,
        contact_phone=contact_phone,
        company_url=company_url,
    )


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
