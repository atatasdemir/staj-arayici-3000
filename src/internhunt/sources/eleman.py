"""Eleman.net adapter (https://www.eleman.net).

Site facts (verified during milestone 5):
- robots.txt allows job listing pages and disallows some query patterns
  (*.asp$, *.html$, *?t=arama*, *?yazi=*, *?uyelik_tipi=*, */firma/*ilanlar*).
  The adapter uses public /is-ilanlari/... and /is-ilani/... HTML pages only.
- Terms/usage pages checked (/uyelik-sozlesmesi, /site-kullanim-sartlari)
  returned 404 (terms body not extractable/verified). No explicit scraping
  prohibition was found in accessible pages, but terms could not be fully
  verified; adapter ships disabled by default in config.yaml; enable knowingly.
- Search pages are server-rendered HTML. The search form on /is-ilanlari is a
  GET form: ?aranan=<query>&arandi=e (verified live Dec 2026). The OLD path
  form (/is-ilanlari/<city>-<query>) silently fell back to the unfiltered
  generic listing for unknown slugs - that was the source of a flood of
  irrelevant full-time jobs - and the sehir field does NOT filter server-side
  (identical card sets with/without it), so city filtering happens client-side.
- List cards: <div ... id="ilan_id_<id>"> chunks with c-showcase-box__title
  (job title), c-showcase-box__subtitle after the location-01 icon (city -
  district), c-showcase-box__text spans (snippet/description).
- Detail pages: /is-ilani/<slug>-i<id>. JobPosting JSON-LD carries
  jobLocation (addressLocality/addressRegion/addressCountry="TR"); the page
  <title> is "<job> - <city> - <company> - İlan No : <id> | Eleman.net".

- On 28 Dec 2026 the site began answering every request with 403, starting with
  the first one of a run, after working normally the day before. The adapter
  stops at the first refusal and stays away for COOLDOWN_HOURS; it never tries
  to get around it.

Selectors/URL patterns are kept here only (never guessed).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import partial
from html import unescape
from urllib.parse import urlencode, urljoin

from internhunt.sources import base
from internhunt.sources.base import HttpStatusError, Listing, SourceAdapter, SourceError
from internhunt.sources.pacing import SearchPacer, local_time, utc_now
from internhunt.sources.parsing import (
    clean_text,
    find_job_posting,
    html_to_text,
    posting_company,
    posting_location,
)
from internhunt.text import fold

BASE_URL = "https://www.eleman.net"
SEARCH_BASE = f"{BASE_URL}/is-ilanlari"
# Verified live: "stajyer mühendis" as a GET query returns a genuine search
# page (3 results); use it as the guaranteed fallback query.
DEFAULT_QUERY = "stajyer mühendis"

# The site refusing this client. Never retried and never worked around.
BLOCK_STATUSES = frozenset({403, 429})
# How long to leave the site alone after a refusal: a daily run tries once.
COOLDOWN_HOURS = 20.0

_LISTING_HREF_RE = re.compile(r'href="(https://www\.eleman\.net/is-ilani/[^"]+)"', re.I)
_PAGE_TEXT_RE = re.compile(r'class="d-information">\s*<div[^>]*>(.*?)</div>', re.S | re.I)
_CHUNK_SPLIT_RE = re.compile(r'(?=<div[^>]*id="ilan_id_\d+")')
_CARD_TITLE_RE = re.compile(
    r'<h3[^>]*class="[^"]*\bc-showcase-box__title\b[^"]*"[^>]*>(.*?)</h3>', re.S | re.I
)
_CARD_LOCATION_RE = re.compile(r'location-01"></i>(.*?)</span>', re.S | re.I)
_CARD_TEXT_RE = re.compile(
    r'<span[^>]*class="[^"]*\bc-showcase-box__text\b[^"]*"[^>]*>(.*?)</span>', re.S | re.I
)
_TITLE_RE = re.compile(r"<title>([\s\S]*?)</title>", re.I)
_H1_RE = re.compile(r"<h1[^>]*>([\s\S]*?)</h1>", re.I)
_META_DESC_RE = re.compile(r'name="description"\s+content="([^"]+)"', re.I)
_LOCATION_RE = re.compile(
    r"\b([A-Z\u00c7\u011e\u0130\u00d6\u015e\u00dc][a-zA-Z\u00e7\u011f\u0131\u00f6\u015f\u00fc\u00c7\u011e\u0130\u00d6\u015e\u00dc]+(?:\s+[A-Z\u00c7\u011e\u0130\u00d6\u015e\u00dc][a-zA-Z\u00e7\u011f\u0131\u00f6\u015f\u00fc\u00c7\u011e\u0130\u00d6\u015e\u00dc]+)*)\s*\(([^)]+)\)"
)

# Words on either side of a tag stay separate words.
_clean = partial(clean_text, tag_as=" ")


@dataclass(slots=True)
class Card:
    url: str
    title: str = ""
    location: str = ""
    snippet: str = ""


# Internship signals required in title/employment_type/description. A general
# full-time job (cleaning, security, waiter, ...) must never pass this.
INTERN_SIGNALS: tuple[str, ...] = (
    "staj",
    "intern",
    "aday mühendis",
    "long-term",
    "uzun dönem",
)


def has_internship_signal(*texts: str) -> bool:
    """True when any text carries one of eleman's internship signals."""
    return base.has_internship_signal(*texts, signals=INTERN_SIGNALS)


_TURKEY_LABELS = {"tr", "turkiye", "turkey"}


def is_country_level_location(location: str) -> bool:
    """True when the location names no city: empty, "TR"-like code, or Türkiye.

    Stricter than parsing.is_country_level_location(): Eleman lists jobs abroad,
    so other country names must not pass the city filter.
    """
    raw = (location or "").strip()
    is_country_code = len(raw) <= 3 and raw.isalpha() and raw.isupper()
    return not raw or is_country_code or fold(raw) in _TURKEY_LABELS


def location_matches_cities(location: str, cities: list[str]) -> bool:
    """Enforce the configured city list against a listing location.

    Empty / country-level locations cannot disprove the configured cities and
    are kept; a specific city must match one of the configured cities
    (Turkish-character tolerant: "İstanbul" matches "Istanbul ...").
    """
    wanted = [c for c in cities if c and c.strip()]
    if not wanted:
        return True
    if is_country_level_location(location):
        return True
    folded = fold(location)
    return any(fold(city) in folded for city in wanted)


def build_search_url(keyword: str) -> str:
    """GET search form of /is-ilanlari: ?aranan=<query>&arandi=e.

    Verified live (Dec 2026): this form always returns a genuine search page
    (the heading echoes the query; a nonsense query yields 0 cards). The old
    path form /is-ilanlari/<city>-<query> silently fell back to the
    unfiltered generic listing for unknown slugs - the root cause of the
    irrelevant-job flood - and the sehir field does not filter server-side,
    so cities are enforced client-side (location_matches_cities).
    """
    query = (keyword or "").strip() or DEFAULT_QUERY
    return f"{SEARCH_BASE}?{urlencode({'aranan': query, 'arandi': 'e'})}"


def parse_cards(html: str) -> list[Card]:
    """Parse list cards; each card keeps its url, title, location and snippet.

    Falls back to bare link scanning when the ilan_id chunk markup is absent
    (e.g. a page with no results or a changed layout).
    """
    raw = html or ""
    seen: set[str] = set()
    cards: list[Card] = []
    chunks = _CHUNK_SPLIT_RE.split(raw)
    if len(chunks) <= 1:
        # No ilan_id chunks: scan links only (title/location unavailable).
        for href in _LISTING_HREF_RE.findall(raw):
            url = urljoin(BASE_URL + "/", href.strip())
            if url in seen:
                continue
            seen.add(url)
            cards.append(Card(url=url))
        return cards
    for chunk in chunks[1:]:
        m_url = _LISTING_HREF_RE.search(chunk)
        if not m_url:
            continue
        url = urljoin(BASE_URL + "/", m_url.group(1).strip())
        if url in seen:
            continue
        seen.add(url)
        m_title = _CARD_TITLE_RE.search(chunk)
        m_loc = _CARD_LOCATION_RE.search(chunk)
        snippets = [_clean(s) for s in _CARD_TEXT_RE.findall(chunk)]
        cards.append(
            Card(
                url=url,
                title=_clean(m_title.group(1)) if m_title else "",
                location=_clean(m_loc.group(1)) if m_loc else "",
                snippet=" ".join(s for s in snippets if s),
            )
        )
    return cards


def _parse_title_fields(page_title: str) -> tuple[str, str, str]:
    # Example: "Stajyer ... Aranıyor - Kocaeli - Tek Pa ... - İlan No : 4803673 | Eleman.net"
    # The job title itself may contain " - ", so city/company are located
    # relative to the "İlan No" marker, never by fixed index - otherwise a
    # title segment (e.g. "Sabit Vardiya Aranıyor") leaked into `location`.
    raw = _clean(page_title)
    raw = re.sub(r"\s*\|\s*Eleman\.net\s*$", "", raw, flags=re.I).strip()
    parts = [p.strip() for p in re.split(r"\s+-\s+", raw) if p.strip()]
    title = parts[0] if parts else raw
    title = re.sub(r"\s+Aranıyor\s*$", "", title, flags=re.I).strip()
    location = ""
    company = ""
    no_idx = next(
        (i for i, part in enumerate(parts) if re.match(r"(?i)ilan\s+no\b", part)),
        None,
    )
    if no_idx is not None and no_idx >= 3:
        # [..., city, company, "İlan No : ..."]
        location = parts[no_idx - 2]
        company = parts[no_idx - 1]
    return title, company, location


def parse_detail(html: str, page_url: str) -> Listing | None:
    # JSON-LD first (fixture-verified), then the page <title>.
    posting = find_job_posting(html) or {}
    title = str(posting.get("title") or "").strip()
    company, _ = posting_company(posting)
    location = posting_location(posting)
    raw_description = posting.get("description")
    description = (
        html_to_text(unescape(raw_description)) if isinstance(raw_description, str) else ""
    )

    m = _TITLE_RE.search(html)
    from_title = _parse_title_fields(unescape(m.group(1)) if m else "")
    title = title or from_title[0]
    company = company or from_title[1]
    location = location or from_title[2]

    if not title:
        m = _H1_RE.search(html)
        if m:
            title = _clean(m.group(1))

    if not description:
        # The page's own text; the meta description is only a short teaser.
        m = _PAGE_TEXT_RE.search(html)
        if m:
            description = html_to_text(m.group(1))
    if not description:
        m = _META_DESC_RE.search(html)
        if m:
            description = _clean(m.group(1))

    if not title:
        return None

    return Listing(
        title=title,
        company=company,
        location=location,
        url=page_url,
        apply_url=page_url,
        posted_date=str(posting.get("datePosted") or "")[:10] or None,
        employment_type="Staj" if "staj" in title.casefold() else "",
        description=description,
    )


class ElemanAdapter(SourceAdapter):
    id = "eleman"

    def __init__(self, http, log=None, db=None, now=utc_now) -> None:
        super().__init__(http, log=log)
        # Only its cooldown is used: every search is sent in every run.
        self.pacer = SearchPacer(
            self.id, db, max_searches=0, cooldown_hours=COOLDOWN_HOURS, now=now
        )

    def _refused(self, exc: SourceError) -> bool:
        """Whether the site refused us; if so, the cooldown starts."""
        if not (isinstance(exc, HttpStatusError) and exc.status_code in BLOCK_STATUSES):
            return False
        until = self.pacer.start_cooldown()
        if until is not None:
            self.log(
                f"eleman: refused (HTTP {exc.status_code}) - not contacting the site again "
                f"until {local_time(until)} ({COOLDOWN_HOURS:g} h cooldown)",
                "warning",
            )
        return True

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        self.pacer.start_run()
        self.skip_expiry = False
        until = self.pacer.blocked_until()
        if until is not None:
            # Asking again while refused can only prolong it.
            self.skip_expiry = True
            self.report_problem(
                f"Eleman.net refused an earlier run; not contacting it until {local_time(until)}. "
                "Stored listings are kept."
            )
            return []

        # Eleman.net: real searches via ?aranan=<query>&arandi=e (the old
        # path form fell back to the unfiltered generic list - see module
        # docstring). Cities are enforced client-side: the sehir field does
        # not filter server-side (verified live).
        queries = [k.strip() for k in keywords if k.strip()] or [DEFAULT_QUERY]
        if not any(
            "stajyer" in q.casefold() and ("muhendis" in q.casefold() or "mühendis" in q.casefold())
            for q in queries
        ):
            queries = [DEFAULT_QUERY] + queries
        queries = list(dict.fromkeys(queries))  # dedupe, save fetches

        cities = [c for c in locations if c and c.strip()]
        seen_urls: set[str] = set()
        out: list[Listing] = []
        failures: list[str] = []
        refusal: SourceError | None = None
        raw_total = 0
        dropped_signal = 0
        dropped_city = 0

        for query in queries:
            if refusal is not None:
                break
            url = build_search_url(query)
            try:
                resp = self.http.get(url, no_retry=BLOCK_STATUSES)
            except SourceError as exc:
                if self._refused(exc):
                    refusal = exc
                    break
                failures.append(f"{query}: {exc}")
                self.log(f"search failed for {query!r}: {exc}", "warning")
                continue
            cards = parse_cards(resp.text)
            raw_total += len(cards)
            # Raw count BEFORE filtering so a redesign (0 cards) stays
            # distinguishable from "everything was filtered out".
            self.log(f"eleman/{query!r}: {len(cards)} raw card(s) before filtering", "info")
            if not cards:
                self.log(
                    f"eleman/{query!r}: 0 cards parsed (no results for this "
                    "query, or the list markup changed)",
                    "warning",
                )
                continue

            for card in cards:
                if card.url in seen_urls:
                    continue
                seen_urls.add(card.url)

                # Pre-filter on card data so irrelevant detail pages are
                # never fetched (title + snippet ~ title + description).
                card_text = f"{card.title} {card.snippet}".strip()
                if card_text and not has_internship_signal(card_text):
                    dropped_signal += 1
                    continue
                if not location_matches_cities(card.location, cities):
                    dropped_city += 1
                    continue

                try:
                    detail = self.http.get(card.url, no_retry=BLOCK_STATUSES)
                    listing = parse_detail(detail.text, str(detail.url))
                except SourceError as exc:
                    if self._refused(exc):
                        refusal = exc
                        break
                    self.skip_expiry = True
                    self.log(f"detail fetch failed: {card.url} ({exc})", "warning")
                    continue
                if listing is None:
                    continue

                # Post-filter on the fully parsed listing (title /
                # employment_type / description + final location).
                if not has_internship_signal(
                    listing.title, listing.employment_type, listing.description
                ):
                    dropped_signal += 1
                    continue
                if not location_matches_cities(listing.location, cities):
                    dropped_city += 1
                    continue
                out.append(listing)

        if refusal is not None:
            if not out:
                raise SourceError(f"Eleman.net refused the app - {refusal}")
            self.skip_expiry = True
            self.report_problem(f"stopped after a refusal, earlier results kept: {refusal}")
        elif len(failures) == len(queries):
            raise SourceError(f"every search failed - {failures[0]}")
        elif failures:
            self.skip_expiry = True
            self.report_problem(f"eleman: {len(failures)} of {len(queries)} searches failed")
        elif not raw_total:
            self.skip_expiry = True
            self.report_problem("eleman: no cards on any results page - the page may have changed")

        if dropped_signal:
            self.log(
                f"eleman: dropped {dropped_signal} non-internship listing(s) "
                "(no staj/stajyer/intern signal in title, employment type or description)",
                "info",
            )
        if dropped_city:
            self.log(
                f"eleman: dropped {dropped_city} listing(s) outside the "
                f"configured cities ({', '.join(cities) or 'none configured'})",
                "info",
            )
        if not out:
            self.log(
                "eleman: 0 listings after filtering - check keywords/cities in "
                "config.yaml, or the site currently has no matching internships",
                "warning",
            )
        else:
            self.log(
                f"eleman: {len(out)} listing(s) kept of {raw_total} raw card(s)",
                "info",
            )
        return out
