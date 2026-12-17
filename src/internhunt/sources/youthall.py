"""Youthall adapter (https://www.youthall.com).

Site facts (verified live during milestone 2, fixtures in tests/fixtures/):

- robots.txt: `User-agent: *` allows the jobs pages.
- **Terms conflict**: the user agreement explicitly prohibits "collecting data
  by means of bots, scrapers or similar automated tools" (§14.4) and bulk
  extraction (§11.6). Therefore this adapter ships DISABLED in config.yaml;
  enable it only knowingly. See AGENTS.md.
- The list is server-rendered HTML: GET /en/jobs/?type[]=internship
  &type[]=mt_internship[&city[]=N]. No JSON endpoint. It is paginated at 18
  cards a page, and the `rel="next"` link keeps the type and city filters.
- The site's own `query=` search is not usable (checked Dec 2026): multi-word
  queries such as "stajyer mühendis" return nothing, and even `query=staj`
  misses most internships. The adapter never sends one; it reads the whole
  city-filtered list and applies the configured keywords here (`is_relevant`).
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

from internhunt.sources.base import Listing, SourceAdapter, SourceError, _fold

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
NEXT_LINK_RE = re.compile(r'<a\b[^>]*\brel="next"[^>]*>')
HREF_RE = re.compile(r'\bhref="([^"]+)"')
# Upper bound on list pages per run, whatever the next links say.
MAX_PAGES = 10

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


def next_page_url(html: str, page_url: str) -> str:
    """URL of the following results page, or "" on the last one."""
    link = NEXT_LINK_RE.search(html)
    href = HREF_RE.search(link.group(0)) if link else None
    return urljoin(page_url, unescape(href.group(1))) if href else ""


# ------------------------------------------------------------------ relevance
#
# All patterns run on folded text (lowercase, no diacritics) and match at a word
# start, so Turkish suffixes are covered: "muhendis" finds "mühendisliği".

# Keyword words that say "internship" but nothing about the field.
_GENERIC_KEYWORD_WORDS = (
    "staj", "intern", "program", "student", "ogrenci", "trainee", "donem", "uzun",
)
# Relevant whatever the keywords are: engineering, or open to every department.
_ENGINEERING_RE = re.compile(r"\b(?:muhendis|engineer)")
_ALL_DEPARTMENTS_RE = re.compile(
    r"\b(?:tum|butun) bolumler(?!le| ile)"  # not "tüm bölümlerle (çalışmak)"
    r"|\bher bolumden"
    r"|\b(?:from|open to) (?:all|any) (?:departments?|majors?|disciplines?)\b"
)
# A posting titled like this is for another field, even if it accepts engineers
# or "all departments" - unless the title itself says engineer.
_UNRELATED_TITLE_RE = re.compile(
    r"\b(?:satis|sales\b|turizm|tourism\b|otel|hotel|hukuk|avukat|law\b|legal\b)"
)
# Keyword terms too common in other fields' descriptions ("tasarım ekipleri").
_TITLE_ONLY_TERMS = frozenset({"tasarim"})
# Phrases that contain a term but say nothing about the job: content creation,
# and software companies describing themselves.
_FALSE_FRIENDS_RE = re.compile(
    r"\b(?:icerik|video) uretim\w*|\b(?:software|yazilim) (?:engineer|muhendis)\w*"
)


def _normalize(text: str) -> str:
    return _fold(text).replace("makina", "makine")  # both spellings are common


def _mentions(terms: frozenset[str], text: str) -> bool:
    return any(re.search(rf"\b{term}", text) for term in terms)


def domain_terms(keywords: list[str]) -> frozenset[str]:
    """The field words in the configured keywords, as match prefixes.

    ["makine mühendisliği stajı", "otomotiv staj"] -> {"makine", "muhendis", "otomotiv"}
    """
    words = re.findall(r"[a-z]{4,}", _normalize(" ".join(keywords)))
    return frozenset(
        word[:8] for word in words if not word.startswith(_GENERIC_KEYWORD_WORDS)
    )


def has_unrelated_title(title: str) -> bool:
    """True for sales/tourism/law titles that don't also say engineer."""
    heading = _normalize(title)
    return bool(_UNRELATED_TITLE_RE.search(heading)) and not _ENGINEERING_RE.search(heading)


def is_relevant(title: str, description: str, terms: frozenset[str]) -> bool:
    """Whether a posting fits the configured field or is open to every department."""
    if has_unrelated_title(title):
        return False
    heading = _normalize(title)
    if _ENGINEERING_RE.search(heading) or _mentions(terms, heading):
        return True
    body = _FALSE_FRIENDS_RE.sub(" ", _normalize(description))
    return bool(
        _ENGINEERING_RE.search(body)
        or _ALL_DEPARTMENTS_RE.search(body)
        or _mentions(terms - _TITLE_ONLY_TERMS, body)
    )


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

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not keywords:
            raise SourceError("no keywords configured (config: keywords)")

        cards = self._list_internships(locations)
        if not cards:
            # A real "no results" page. Not a failure, but not proof that stored
            # listings were taken down either.
            self.skip_expiry = True
            self.log(
                "no internships listed for the configured cities (valid empty-state "
                "page); existing listings will not be expired",
                "warning",
            )
            return []

        terms = domain_terms(keywords)
        listings: list[Listing] = []
        dropped: list[str] = []
        for card in cards.values():
            if has_unrelated_title(card.title):
                dropped.append(card.title)  # no need to fetch its page
                continue
            listing, description_read = self._detail_listing(card)
            # Without the description there is nothing to judge by: keep the card.
            if description_read and not is_relevant(
                listing.title, f"{card.snippet}\n{listing.description}", terms
            ):
                dropped.append(listing.title)
                continue
            listings.append(listing)

        self.log(
            f"{len(cards)} raw card(s), {len(listings)} kept, "
            f"{len(dropped)} dropped as unrelated",
            "info" if listings else "warning",
        )
        if dropped:
            self.log("dropped as unrelated: " + "; ".join(dropped))
        return listings

    def _city_params(self, html: str, locations: list[str]) -> list[tuple[str, str]]:
        if not locations:
            return []
        city_map = parse_city_map(html)
        if not city_map:
            self.log("city filter panel could not be parsed; no city filter", "warning")
            return []
        ids, unmatched = match_cities(locations, city_map)
        if unmatched:
            self.log("no city id for: " + ", ".join(unmatched))
        if ids:
            self.log(f"city filter applied for {len(ids)} configured city(ies)")
        return [("city[]", city_id) for city_id in ids]

    def _list_internships(self, locations: list[str]) -> dict[str, Card]:
        """Every internship listed for the configured cities, keyed by URL."""
        params = [("type[]", job_type) for job_type in JOB_TYPES]
        response = self.http.get(SEARCH_URL, params=params)
        city_params = self._city_params(response.text, locations)
        if city_params:
            # The city ids come from the page itself, so this takes a second request.
            response = self.http.get(SEARCH_URL, params=params + city_params)

        html = response.text
        found = parse_search_cards(html)
        if not found and not (GRID_RE.search(html) and EMPTY_STATE_RE.search(html)):
            raise SourceError(
                "no result cards and no empty-state marker - "
                "page structure changed or the response was blocked"
            )
        cards = {card.url: card for card in found}

        url = next_page_url(html, str(response.url))
        for page in range(2, MAX_PAGES + 1):
            if not url:
                break
            try:
                response = self.http.get(url)
                found = parse_search_cards(response.text)
                if not found:
                    raise SourceError("no result cards on it")
            except SourceError as exc:
                # Keep what we have, but a partial list must not expire anything.
                self.skip_expiry = True
                self.log(f"could not read results page {page}: {exc}", "warning")
                break
            for card in found:
                cards.setdefault(card.url, card)
            url = next_page_url(response.text, str(response.url))
        else:
            if url:
                self.skip_expiry = True
                self.log(f"stopped after {MAX_PAGES} results pages", "warning")
        return cards

    def _detail_listing(self, card: Card) -> tuple[Listing, bool]:
        """The listing for a card, and whether its description could be read."""
        try:
            response = self.http.get(card.url)
        except SourceError as exc:
            self.log(
                f"detail fetch failed, storing card data only: {card.url} ({exc})",
                "warning",
            )
            return _listing_from_card(card), False
        detail = parse_detail(response.text, str(response.url))
        if detail is None:
            self.log(
                f"no JobPosting JSON-LD, storing card data only: {card.url}",
                "warning",
            )
            return _listing_from_card(card), False
        return _merge(card, detail), bool(detail.description)


__all__ = [
    "BASE_URL",
    "Card",
    "DetailData",
    "YouthallAdapter",
    "domain_terms",
    "extract_contacts",
    "has_unrelated_title",
    "html_to_text",
    "is_relevant",
    "match_cities",
    "next_page_url",
    "parse_city_map",
    "parse_detail",
    "parse_search_cards",
]
