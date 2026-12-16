"""Youthall adapter (https://www.youthall.com).

Site facts (verified live during milestone 2, fixtures in tests/fixtures/):

- robots.txt: `User-agent: *` allows the jobs pages.
- **Terms conflict**: the user agreement explicitly prohibits "collecting data
  by means of bots, scrapers or similar automated tools" (§14.4) and bulk
  extraction (§11.6). Therefore this adapter ships DISABLED in config.yaml;
  enable it only knowingly. See AGENTS.md.
- Search is server-rendered HTML: GET /en/jobs/?query=...&type[]=internship
  &type[]=mt_internship[&city[]=N]. No JSON endpoint, no pagination on query
  searches (page 1 only).
- The filter panel on the same page carries `city[]` inputs with numeric ids
  and Turkish labels; the id map is parsed from the page, never guessed.
- Result cards live in <div id="internshipsGrid"> as `div.jobs > a` cards.
- Detail pages embed schema.org JobPosting JSON-LD: title, description (HTML),
  datePosted, validThrough, employmentType, hiringOrganization, jobLocation.
  Apply link is an `.../apply/` anchor. Contacts: youthall listings do not
  expose e-mails/phones in the job text — extraction runs over the JSON-LD
  description only and honestly returns empty when nothing is there.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from html import unescape
from urllib.parse import urljoin

from internhunt.sources.base import HttpClient, Listing, SourceAdapter, SourceError

BASE_URL = "https://www.youthall.com"
SEARCH_URL = f"{BASE_URL}/en/jobs/"
# Internship-focused job types (values observed in the site's filter form).
JOB_TYPES: tuple[str, ...] = ("internship", "mt_internship")

# --- search page -------------------------------------------------------------
# Rendered next to an empty #internshipsGrid when a search genuinely has no hits.
EMPTY_STATE_RE = re.compile(r'class="c-jobs-empty[ "]')
GRID_RE = re.compile(
    r'id="internshipsGrid"(.*?)(?:<div class="c-jobs-section-head">|$)', re.S
)
CARD_RE = re.compile(r'<div class="jobs">\s*<a href="([^"]+)">([\s\S]*?)</a>')
TITLE_RE = re.compile(r'<div class="jobs-content-title">\s*<h5>([\s\S]*?)</h5>')
LOGO_TAG_RE = re.compile(r"<img[^>]*jobs-content-logo[^>]*>")
ALT_RE = re.compile(r'\balt="([^"]*)"')
DESC_RE = re.compile(r'<div class="jobs-content-desc">([\s\S]*?)</div>')
TAG_RE = re.compile(r'<div class="jobs-tag">([\s\S]*?)</div>')
CITY_INPUT_RE = re.compile(
    r'<input[^>]*name="city\[\]"[^>]*value="(\d+)"[^>]*>'
    r"[\s\S]{0,600}?<span>([^<]+)</span>"
)

# --- detail page -------------------------------------------------------------
LD_JSON_RE = re.compile(r'<script type="application/ld\+json">([\s\S]*?)</script>')
APPLY_HREF_RE = re.compile(r'href="([^"]*/apply/)"')

# Contact extraction runs over *actual page text* only (the JSON-LD description
# is the job post content). Never invent anything that is not written there.
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+90[\s.-]*)?5\d{2}[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)"
    r"|(?<!\d)(?:\+90[\s.-]*)?0\d{2,3}[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)"
)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")


@dataclass(slots=True)
class Card:
    """One result card from the search grid (level of detail before a detail fetch)."""

    url: str
    title: str
    company: str = ""
    location: str = ""
    snippet: str = ""
    employment_type: str = ""


@dataclass(slots=True)
class DetailData:
    """Fields parsed from a detail page's JobPosting JSON-LD + apply link."""

    title: str = ""
    company: str = ""
    description: str = ""
    posted_date: str | None = None
    deadline: str | None = None
    employment_type: str = ""
    apply_url: str = ""
    company_url: str = ""
    contact_email: str = ""
    contact_phone: str = ""
    location: str = ""


# --------------------------------------------------------------------- helpers


def html_to_text(html: str) -> str:
    """Plain text with line breaks (used for JSON-LD HTML descriptions)."""
    if not html:
        return ""
    with_breaks = re.sub(
        r"<(?:br|/p|/div|/li|/h[1-6]|/tr)\s*/?>", "\n", html, flags=re.I
    )
    text = unescape(_TAG_RE.sub("", with_breaks))
    lines = [_WS_RE.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def extract_contacts(text: str) -> tuple[str, str]:
    """(email, phone) actually written in the page text; empty strings if none."""
    if not text:
        return "", ""
    email = EMAIL_RE.search(text)
    phone = PHONE_RE.search(text)
    return (email.group(0) if email else ""), (phone.group(0) if phone else "")


def _norm_city(value: str) -> str:
    """Fold Turkish/Latin diacritics so 'İstanbul' matches 'Istanbul' too."""
    folded = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in folded if not unicodedata.combining(ch)).casefold().strip()


def _clean_text(raw: str) -> str:
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub("", raw))).strip()


def parse_city_map(html: str) -> dict[str, str]:
    """City filter panel: {'İstanbul': '1', ...}. Ids come from the page itself."""
    return {
        label.strip(): city_id
        for city_id, label in CITY_INPUT_RE.findall(html)
        if label.strip()
    }


def match_cities(
    wanted: list[str], city_map: dict[str, str]
) -> tuple[list[str], list[str]]:
    """Match configured city names against the site's labels.

    Returns (ids to send as city[], configured names with no match).
    """
    by_norm = {_norm_city(label): city_id for label, city_id in city_map.items()}
    ids: list[str] = []
    unmatched: list[str] = []
    for name in wanted:
        city_id = by_norm.get(_norm_city(name))
        if city_id is None:
            unmatched.append(name)
        elif city_id not in ids:
            ids.append(city_id)
    return ids, unmatched


# ---------------------------------------------------------------- search page


def parse_search_cards(html: str) -> list[Card]:
    """Extract result cards from the #internshipsGrid section (may be empty)."""
    grid = GRID_RE.search(html)
    if not grid:
        return []
    cards: list[Card] = []
    for url, body in CARD_RE.findall(grid.group(1)):
        title_m = TITLE_RE.search(body)
        logo_m = LOGO_TAG_RE.search(body)
        desc_m = DESC_RE.search(body)
        company = ""
        if logo_m:
            alt_m = ALT_RE.search(logo_m.group(0))
            if alt_m:
                company = re.sub(r"\s+logo$", "", unescape(alt_m.group(1)), flags=re.I)
        location = ""
        employment = ""
        for tag in TAG_RE.findall(body):
            if "fa-map-marker-alt" in tag:
                # Multi-location cards show the first city followed by "+".
                location = _clean_text(re.split(r"\+", tag, maxsplit=1)[0])
            elif "fa-briefcase" in tag:
                employment = _clean_text(tag)
        cards.append(
            Card(
                url=urljoin(BASE_URL, url),
                title=_clean_text(title_m.group(1)) if title_m else "",
                company=company,
                location=location,
                snippet=_clean_text(desc_m.group(1)) if desc_m else "",
                employment_type=employment,
            )
        )
    return cards


# ---------------------------------------------------------------- detail page


def _date_only(value) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    match = re.match(r"(\d{4}-\d{2}-\d{2})", value)
    return match.group(1) if match else None


def _job_locations(job_location) -> str:
    if isinstance(job_location, dict):
        job_location = [job_location]
    if not isinstance(job_location, list):
        return str(job_location or "")
    places: list[str] = []
    for place in job_location:
        if not isinstance(place, dict):
            continue
        address = place.get("address") or {}
        if isinstance(address, dict):
            label = address.get("addressLocality") or address.get("addressRegion") or ""
        else:
            label = str(address)
        if label and label not in places:
            places.append(label)
    return ", ".join(places)


def _organization_url(org) -> str:
    """The company's own site (`sameAs`), never the youthall profile page."""
    if not isinstance(org, dict):
        return ""
    same_as = org.get("sameAs")
    if isinstance(same_as, list):
        same_as = next((v for v in same_as if isinstance(v, str)), "")
    return same_as if isinstance(same_as, str) else ""


def _find_job_posting(html: str) -> dict | None:
    for raw in LD_JSON_RE.findall(html):
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return item
    return None


def parse_detail(html: str, page_url: str) -> DetailData | None:
    """Parse a detail page; None when no JobPosting JSON-LD is present."""
    posting = _find_job_posting(html)
    if posting is None:
        return None

    description_html = posting.get("description") or ""
    description_text = html_to_text(description_html)
    contact_email, contact_phone = extract_contacts(description_text)

    employment = posting.get("employmentType") or ""
    if isinstance(employment, list):
        employment = "/".join(str(item) for item in employment)

    apply_m = APPLY_HREF_RE.search(html)
    hiring = posting.get("hiringOrganization") or {}
    company = hiring.get("name") if isinstance(hiring, dict) else ""

    return DetailData(
        title=str(posting.get("title") or ""),
        company=str(company or ""),
        description=description_text,
        posted_date=_date_only(posting.get("datePosted")),
        deadline=_date_only(posting.get("validThrough")),
        employment_type=str(employment),
        apply_url=urljoin(page_url, apply_m.group(1)) if apply_m else "",
        company_url=_organization_url(hiring),
        contact_email=contact_email,
        contact_phone=contact_phone,
        location=_job_locations(posting.get("jobLocation")),
    )


# -------------------------------------------------------------------- adapter


def _listing_from_card(card: Card) -> Listing:
    """Degraded but honest listing when the detail page could not be used."""
    return Listing(
        title=card.title,
        company=card.company,
        location=card.location,
        url=card.url,
        employment_type=card.employment_type,
        description=card.snippet,
    )


def _merge(card: Card, detail: DetailData) -> Listing:
    """Card carries what the grid shows; detail overrides with JSON-LD truth."""
    return Listing(
        title=detail.title or card.title,
        company=detail.company or card.company,
        # The grid's location is the site's display value and keeps the dedupe
        # key stable; JSON-LD localities are a fallback for multi-city postings.
        location=card.location or detail.location,
        url=card.url,
        apply_url=detail.apply_url,
        posted_date=detail.posted_date,
        deadline=detail.deadline,
        employment_type=card.employment_type or detail.employment_type,
        description=detail.description or card.snippet,
        contact_email=detail.contact_email,
        contact_phone=detail.contact_phone,
        company_url=detail.company_url,
    )


class YouthallAdapter(SourceAdapter):
    id = "youthall"

    @staticmethod
    def _search_params(keyword: str, city_params: list[tuple[str, str]]) -> list[tuple[str, str]]:
        params: list[tuple[str, str]] = [("query", keyword)]
        params.extend(("type[]", job_type) for job_type in JOB_TYPES)
        params.extend(city_params)
        return params

    def _search_page(self, keyword: str, city_params: list[tuple[str, str]]) -> str:
        return self.http.get(SEARCH_URL, params=self._search_params(keyword, city_params)).text

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not keywords:
            raise SourceError("no keywords configured (config: keywords)")

        cards: dict[str, Card] = {}
        city_map: dict[str, str] | None = None
        city_params: list[tuple[str, str]] = []

        for keyword in keywords:
            html = self._search_page(keyword, city_params)
            if city_map is None:
                city_map = parse_city_map(html)
                if not city_map:
                    self.log("city filter panel could not be parsed; no city filter", "warning")
                else:
                    ids, unmatched = match_cities(locations, city_map)
                    if unmatched:
                        self.log(
                            "no city id for: " + ", ".join(unmatched), "info"
                        )
                    if ids:
                        city_params = [("city[]", city_id) for city_id in ids]
                        self.log(
                            f"city filter applied for {len(ids)} configured city(ies)",
                            "info",
                        )
                        # First keyword was fetched before the map was known: redo it.
                        html = self._search_page(keyword, city_params)

            found = parse_search_cards(html)
            if not found and not (GRID_RE.search(html) and EMPTY_STATE_RE.search(html)):
                raise SourceError(
                    f"{keyword}: no result cards and no empty-state marker - "
                    "page structure changed or the response was blocked"
                )
            fresh = sum(1 for card in found if card.url not in cards)
            for card in found:
                cards.setdefault(card.url, card)
            self.log(f"query {keyword!r}: {len(found)} card(s), {fresh} new", "info")

        if not cards:
            # A real "no results" page for every keyword. Not a failure, but not
            # proof that stored listings were taken down either.
            self.inconclusive = True
            self.log(
                "0 results for every keyword (valid empty-state pages) - keywords/cities "
                "may be too narrow; existing listings will not be expired",
                "warning",
            )
            return []

        listings: list[Listing] = []
        for card in cards.values():
            listings.append(self._detail_listing(card))
        return listings

    def _detail_listing(self, card: Card) -> Listing:
        try:
            response = self.http.get(card.url)
        except SourceError as exc:
            self.log(
                f"detail fetch failed, storing card data only: {card.url} ({exc})",
                "warning",
            )
            return _listing_from_card(card)
        detail = parse_detail(response.text, str(response.url))
        if detail is None:
            self.log(
                f"no JobPosting JSON-LD, storing card data only: {card.url}",
                "warning",
            )
            return _listing_from_card(card)
        return _merge(card, detail)


__all__ = [
    "BASE_URL",
    "Card",
    "DetailData",
    "YouthallAdapter",
    "extract_contacts",
    "html_to_text",
    "match_cities",
    "parse_city_map",
    "parse_detail",
    "parse_search_cards",
]
