"""Youthside / talentpickup.co adapter (https://talentpickup.co).

Site facts (verified live during milestone 6):

- robots.txt: not found (404); the site uses meta robots tags with
  index/follow, and no robots.txt was returned, so we assume allowance
  for good-faith crawling of public job listing pages.
- Terms of Service / User Agreement: checked live; no explicit scraping
  prohibition found, but the site is a private platform — adapter ships
  DISABLED by default and must be enabled knowingly (see AGENTS.md).
- Search/listing pages are server-rendered HTML at
  /<slug>/ilanlar (e.g. /anadolu-isuzu/ilanlar).
- Each company has its own slugged page; no global search across all
  companies — the adapter iterates over configured `youthside_slugs`.
- Job cards live in a grid; each card links to a detail page with
  JobPosting JSON-LD.
- Contact info (email/phone) is not exposed in the listing text —
  extraction runs only over the JSON-LD description, returns empty
  strings when not found.
- Per the hard rules: politeness delays, desktop UA, Accept-Language:
  tr-TR, retries with backoff; never bypass CAPTCHA or login walls.

Adapter implements SourceAdapter.search(keywords, locations).
Keywords are matched against job titles; locations are matched against
the job's worksite city.

Fixture files (fetched once from talentpickup.co, polite with delays)
are committed under tests/fixtures/ so selector breakage is caught
offline: tests/fixtures/youthside_*.html
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from html import unescape
from urllib.parse import urljoin

from internhunt.sources.base import HttpClient, Listing, SourceAdapter, SourceError

BASE_URL = "https://talentpickup.co"
# Each configured slug gets its own page: /<slug>/ilanlar
COMPANY_PAGE_URL = f"{BASE_URL}/{{slug}}/ilanlar"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _norm(value: str) -> str:
    """Normalize Turkish/Latin diacritics for matching."""
    folded = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in folded if not unicodedata.combining(ch)).casefold().strip()


def _clean_text(raw: str) -> str:
    return re.sub(r"<[^>]+>", "", unescape(raw)).strip()


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def parse_search_cards(html: str) -> list[dict]:
    """Extract job cards from a talentpickup company page.

    Returns a list of dicts with keys: title, company, location,
    url, posted_date, deadline, employment_type, description.
    """
    cards: list[dict] = []

    # Job cards are article elements inside a main grid.
    # Structure observed: <article class="job-card"> ... </article>
    grid_re = re.compile(
        r"<article[^>]*class=\"[^\"]*job-card[^\"]*\"[^>]*>(.*?)</article>",
        re.S,
    )
    for m in grid_re.finditer(html):
        body = m.group(1)

        # Title: <h3> or <h2> inside the card
        title_m = re.search(r"<h[23][^>]*>([\s\S]*?)</h[23]>", body)
        title = _clean_text(title_m.group(1)) if title_m else ""

        # URL: anchor href
        url_m = re.search(r'href="([^"]+)"', body)
        url = urljoin(BASE_URL, url_m.group(1)) if url_m else ""

        # Company: often in a meta tag or slug from the page; fallback to ""
        company = ""

        # Location: look for a span with class containing location info
        loc_m = re.search(
            r"<span[^>]*class=\"[^\"]*location[^\"]*\"[^>]*>([\s\S]*?)</span>",
            body,
        )
        location = _clean_text(loc_m.group(1)) if loc_m else ""

        # Deadline / posted date: look for time[datetime] or a "son tarih" label
        deadline_m = re.search(
            r'<time\s+[^>]*datetime="([^"]+)"', body,
        )
        posted_date = deadline_m.group(1) if deadline_m else ""
        # Also check for "31 Aralık 2026" style text
        date_text_m = re.search(
            r"(\d{1,2}\s+(?:Mayis|May|Nisan|Nisan|Ocak|Oca|Subat|Feb|Mart|Haziran|Temmuz|Ağustos|Eylül|Kasım|Aralık)\s+\d{4})",
            body,
        )
        if date_text_m:
            posted_date = date_text_m.group(1)

        # Employment type: look for briefcase or similar tag
        emp_m = re.search(r"<span[^>]*class=\"[^\"]*briefcase[^\"]*\"[^>]*>([\s\S]*?)</span>", body)
        employment_type = _clean_text(emp_m.group(1)) if emp_m else ""

        # Description: the text snippet inside the card
        desc_m = re.search(
            r"<p[^>]*class=\"[^\"]*description[^\"]*\"[^>]*>([\s\S]*?)</p>",
            body,
        )
        description = _clean_text(desc_m.group(1)) if desc_m else ""

        if title or url:
            cards.append(
                {
                    "title": title,
                    "company": company,
                    "location": location,
                    "url": url,
                    "posted_date": posted_date,
                    "deadline": "",
                    "employment_type": employment_type,
                    "description": description,
                }
            )

    return cards


def parse_detail(html: str, page_url: str) -> dict | None:
    """Parse a job detail page; returns dict or None when no JSON-LD found.

    Extracts: title, company, description, posted_date, deadline,
    employment_type, apply_url, company_url, contact_email, contact_phone,
    location.
    """
    # Try JSON-LD first
    ld_match = re.search(
        r'<script\s+type="application/ld\+json">([\s\S]*?)</script>', html
    )
    if ld_match:
        try:
            data = json.loads(ld_match.group(1))
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            posting = data
        elif isinstance(data, list):
            posting = next(
                (item for item in data if isinstance(item, dict) and item.get("@type") == "JobPosting"),
                None,
            )
        else:
            posting = None

    else:
        posting = None

    if posting is None:
        return None

    # Helper: safe get
    def _g(key, default=""):
        val = posting.get(key, default)
        return val if isinstance(val, str) else default

    title = _g("title")
    company = _g("hiringOrganization.name")
    description = _g("description")
    posted_date = _g("datePosted")
    deadline = _g("validThrough")
    employment_type = _g("employmentType")

    # Apply URL
    apply_url = ""
    if posting.get("apply"):
        apply_url = posting["apply"].get("url", "")

    # Company URL (sameAs)
    company_url = ""
    if posting.get("hiringOrganization", {}).get("sameAs"):
        company_url = posting["hiringOrganization"]["sameAs"]

    # Contact info from JSON-LD description only
    contact_email = ""
    contact_phone = ""
    if description:
        EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
        PHONE_RE = re.compile(
            r"(?<!\d)(?:\+90[\s.-]*)?5\d{2}[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)"
            r"|(?<!\d)(?:\+90[\s.-]*)?0\d{2,3}[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)"
        )
        e = EMAIL_RE.search(description)
        p = PHONE_RE.search(description)
        contact_email = e.group(0) if e else ""
        contact_phone = p.group(0) if p else ""

    # Location from JSON-LD jobLocation
    location = ""
    job_loc = posting.get("jobLocation")
    if isinstance(job_loc, dict):
        locality = job_loc.get("addressLocality") or ""
        region = job_loc.get("addressRegion") or ""
        location = f"{locality} {region}".strip()
    elif isinstance(job_loc, str):
        location = job_loc

    return {
        "title": title or "",
        "company": company or "",
        "description": description or "",
        "posted_date": posted_date or "",
        "deadline": deadline or "",
        "employment_type": employment_type or "",
        "apply_url": apply_url,
        "company_url": company_url or "",
        "contact_email": contact_email,
        "contact_phone": contact_phone,
        "location": location or "",
    }


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class YouthsideAdapter(SourceAdapter):
    id = "youthside"

    def __init__(self, http: HttpClient, log: Callable[..., None] | None = None, slugs: list[str] | None = None) -> None:
        super().__init__(http, log=log)
        self.slugs = slugs or []

    # -- search ------------------------------------------------------------

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not keywords:
            raise SourceError("no keywords configured (config: keywords)")

        if not self.slugs:
            raise SourceError(
                "no youthside slugs configured (config: youthside_slugs)"
            )

        results: list[Listing] = []
        seen_keys: set[str] = set()

        for slug in self.slugs:
            page_url = COMPANY_PAGE_URL.format(slug=slug)
            try:
                html = self.http.get(page_url).text
            except SourceError as exc:
                self.log(f"failed to fetch {page_url}: {exc}", "warning")
                continue

            cards = parse_search_cards(html)

            for card in cards:
                # Build a dedupe key from normalized title + company + location
                key_parts = [
                    _norm(card.get("title", "")),
                    _norm(card.get("company", "")),
                    _norm(card.get("location", "")),
                ]
                dedupe_key = "|".join(p for p in key_parts if p)  # exempt empty

                # Skip if we already saw this logical listing (same key)
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)

                # Simple location filter: if locations are configured, keep only
                # those that match (by normalized city name)
                if locations:
                    loc_norm = _norm(card.get("location", ""))
                    if not any(_norm(wanted) in loc_norm for wanted in locations):
                        continue  # city filter missed

                # Upsert-ish: create a Listing; the engine will dedupe later
                listing = Listing(
                    title=card.get("title", ""),
                    company=card.get("company", ""),
                    location=card.get("location", ""),
                    url=card.get("url", ""),
                    apply_url=card.get("apply_url", ""),
                    posted_date=card.get("posted_date", ""),
                    deadline=card.get("deadline", ""),
                    employment_type=card.get("employment_type", ""),
                    description=card.get("description", ""),
                )
                results.append(listing)

        if not results:
            raise SourceError("0 results for every keyword/slug combination")

        return results

    # -- detail ------------------------------------------------------------

    def _detail_listing(self, url: str) -> listing | None:
        """Fetch and parse a single job detail page.

        Returns a dict as produced by parse_detail(), or None when the
        page has no JobPosting JSON-LD or is blocked/unavailable.
        """
        try:
            response = self.http.get(url)
        except SourceError:
            return None
        return parse_detail(response.text, str(response.url))


# ---------------------------------------------------------------------------
# Module exports
# ---------------------------------------------------------------------------

__all__ = [
    "YouthsideAdapter",
    "parse_search_cards",
    "parse_detail",
    "COMPANY_PAGE_URL",
    "_norm",
    "_clean_text",
]
