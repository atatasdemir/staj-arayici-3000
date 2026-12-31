"""Kariyer.net adapter (https://www.kariyer.net).

Site facts (verified live during milestone 3; fixtures in tests/fixtures/):

- robots.txt: `User-agent: *` allows the jobs pages; disallows personal areas,
  /filtre*, /is-ilanlari/+tum+turkiye-*, *?copilot*, *?ckw*; Baiduspider fully blocked.
- **Terms**: the terms body could not be extracted (PerimeterX block on the
  terms page); this adapter therefore ships DISABLED by default in config.yaml,
  consistent with the Youthall decision (M2). Enable knowingly (see NOTES.md here).

- Search is server-rendered HTML: GET /is-ilanlari?kw=<keyword>&ct=<cityId>
  (redirects to /is-ilanleri/<city-slug>?ct=...&kw=...). Pagination via ?cp=N;
  empty state marker: "Aramana uygun bir sonuç bulunamadı".
- Result cards: <div data-test="ad-card" ...> blocks containing
  data-test="ad-card-item" (anchor with href), data-test="ad-card-title" (title),
  data-test="subtitle" (company), data-test="location" (location), and
  data-test="work-model" (work model). Card-level attrs: cityId, cityName,
  positionId, companyId, jobCode, time, workTypeText, sponsor.
- Detail pages: data-test="job-container" (closingDate, lastPublishDate),
  data-test="job-title", data-test="company-name", data-test="company-location",
  data-test="qualifications-and-job-description", data-test="apply-button".
- Pacing (config ``kariyernet:``, see pacing.py): on 25 Dec 2026 the site began to
  answer the first search with 403 after ten good runs. A run now sends at most
  ``max_searches_per_run`` searches and opens at most ``MAX_DETAILS_PER_RUN``
  job pages, best titles first and none for postings already stored with a
  description. It stops for ``cooldown_hours`` after a 403/429.
- Contacts: not exposed in the job text — extraction runs only over the
  description text and honestly returns empty when nothing is found.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from urllib.parse import urljoin

from internhunt.relevance import RelevanceRules, can_be_relevant, score
from internhunt.sources.base import (
    HttpStatusError,
    Listing,
    SourceAdapter,
    SourceError,
    has_internship_signal,
)
from internhunt.sources.pacing import SearchPacer, local_time, utc_now
from internhunt.sources.parsing import clean_text, extract_contacts, html_to_text, match_cities
from internhunt.text import fold

BASE_URL = "https://www.kariyer.net"
SEARCH_URL = f"{BASE_URL}/is-ilanlari"

# Search query params (verified from fixture links: /is-ilanlari?kw=...&cp=1 and ?ct=...).
SEARCH_KEYWORD_PARAM = "kw"
SEARCH_CITY_PARAM = "ct"

# Job pages opened per run. The rest are stored from their card and get a turn in a
# later run. A broad search ("stajyer") can return fifty new postings at once.
MAX_DETAILS_PER_RUN = 5

# The site refusing this client. Never retried and never worked around.
BLOCK_STATUSES = frozenset({403, 429})

# {folded city: its `ct` ids}, read from the cityId/cityName attributes of the saved
# result page (tests/fixtures/kariyernet_search.html). Needed because those attributes
# only name cities that happen to have a card on the page. İstanbul is two cities here.
CITY_IDS: dict[str, tuple[str, ...]] = {
    "istanbul": ("34", "82"),  # Avrupa, Asya
    "kocaeli": ("41",),
}

# ----------------------------------------------------------------- selectors

_CARD_OPEN_RE = re.compile(r'<div[^>]*data-test="ad-card"[^>]*>', re.S)
_ANCHOR_RE = re.compile(r'<a[^>]*data-test="ad-card-item"[^>]*>', re.S)
_ANCHOR_HREF_RE = re.compile(r'href="([^"]+)"')
_TITLE_RE = re.compile(r'<span[^>]*data-test="ad-card-title"[^>]*>(.*?)</span>', re.S)
_SUBTITLE_RE = re.compile(r'<span[^>]*data-test="subtitle"[^>]*>(.*?)</span>', re.S)
_LOCATION_RE = re.compile(r'<span[^>]*data-test="location"[^>]*>(.*?)</span>', re.S)
_WORK_MODEL_RE = re.compile(r'<span[^>]*data-test="work-model"[^>]*>(.*?)</span>', re.S)

_JOB_TITLE_RE = re.compile(r'<div[^>]*data-test="job-title"[^>]*>(.*?)</div>', re.S)
_COMPANY_NAME_RE = re.compile(r'<a[^>]*data-test="company-name"[^>]*>(.*?)</a>', re.S)
_COMPANY_LOCATION_RE = re.compile(
    r'<span[^>]*data-test="company-location"[^>]*>(.*?)</span>', re.S
)
_DESC_RE = re.compile(
    r'<div[^>]*data-test="qualifications-and-job-description"[^>]*>(.*?)</div>', re.S
)
_APPLY_HREF_RE = re.compile(r'href="([^"]*apply[^"]*)"', re.IGNORECASE)
_CLOSING_DATE_RE = re.compile(r'closingDate="([^"]*)"')
_LAST_PUBLISH_RE = re.compile(r'lastPublishDate="([^"]*)"')
_EMPTY_STATE_RE = re.compile(r"Aramana uygun bir sonuç bulunamadı", re.I)


# ------------------------------------------------------------------ helpers


# ----------------------------------------------------------------- datacards


@dataclass(slots=True)
class Card:
    """One result card from the search grid (level of detail before a detail fetch)."""

    url: str
    title: str = ""
    company: str = ""
    location: str = ""
    snippet: str = ""
    employment_type: str = ""
    city_id: str = ""
    city_name: str = ""
    time: str = ""


@dataclass(slots=True)
class DetailData:
    """Fields parsed from a detail page."""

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


# ----------------------------------------------------------------- city parsing


def parse_city_map(html: str) -> dict[str, str]:
    """City filter panel: {'İstanbul': '34', ...}. Ids come from the page itself."""
    city_map: dict[str, str] = {}
    # Try <option value="N">Label</option> patterns first
    opt_re = re.compile(r'<option[^>]*value="(\d+)"[^>]*>([^<]*)</option>', re.S)
    for city_id, label in opt_re.findall(html):
        label_clean = label.strip()
        if label_clean and city_id:
            city_map[label_clean] = city_id
    # Fallback: scan card attrs (cityId + cityName), stripping suffixes like "(Avr.)"
    if not city_map:
        card_attr_re = re.compile(r'cityId="(\d+)"[^>]*cityName="([^"]*)"', re.S)
        for city_id, city_name in card_attr_re.findall(html):
            clean = city_name.strip()
            clean = re.sub(r"\s*\([^)]*\)\s*$", "", clean).strip()
            if clean and city_id and clean not in city_map:
                city_map[clean] = city_id
    return city_map


# ----------------------------------------------------------------- search parsing


def parse_search_cards(html: str) -> list[Card]:
    """Extract result cards from the search page. Returns [] when empty."""
    if _EMPTY_STATE_RE.search(html):
        return []

    cards: list[Card] = []
    starts = list(_CARD_OPEN_RE.finditer(html))
    for idx, m in enumerate(starts):
        next_start = starts[idx + 1].start() if idx + 1 < len(starts) else len(html)
        card_inner = html[m.end():next_start]

        # --- anchor URL ---
        a_m = _ANCHOR_RE.search(card_inner)
        if not a_m:
            continue
        href_m = _ANCHOR_HREF_RE.search(a_m.group(0))
        if not href_m:
            continue
        url = urljoin(BASE_URL, href_m.group(1))

        # --- title ---
        t_m = _TITLE_RE.search(card_inner)
        title = clean_text(t_m.group(1)) if t_m else ""

        # --- company (subtitle) ---
        s_m = _SUBTITLE_RE.search(card_inner)
        company = clean_text(s_m.group(1)) if s_m else ""

        # --- location ---
        l_m = _LOCATION_RE.search(card_inner)
        location = clean_text(l_m.group(1)) if l_m else ""

        # --- work model ---
        wm_m = _WORK_MODEL_RE.search(card_inner)
        work_type = clean_text(wm_m.group(1)) if wm_m else ""

        cards.append(
            Card(
                url=url,
                title=title,
                company=company,
                location=location,
                employment_type=work_type,
            )
        )

    return cards


# ----------------------------------------------------------------- detail parsing


def _date_normalize(value: str | None) -> str | None:
    """Normalize date from DD.MM.YYYY to YYYY-MM-DD, or keep as-is if already ISO."""
    if not value:
        return None
    m = re.match(r"(\d{2})\.(\d{2})\.(\d{4})", value)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m2 = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    if m2:
        return value
    return None


def parse_detail(html: str, page_url: str) -> DetailData | None:
    """Parse a detail page. Returns None when no parseable data found."""
    title_m = _JOB_TITLE_RE.search(html)
    company_m = _COMPANY_NAME_RE.search(html)
    location_m = _COMPANY_LOCATION_RE.search(html)
    desc_m = _DESC_RE.search(html)
    closing_m = _CLOSING_DATE_RE.search(html)
    last_m = _LAST_PUBLISH_RE.search(html)

    if title_m is None and desc_m is None and closing_m is None:
        return None

    title = clean_text(title_m.group(1)) if title_m else ""
    description = html_to_text(desc_m.group(1)) if desc_m else ""
    contact_email, contact_phone = extract_contacts(description)

    apply_m = _APPLY_HREF_RE.search(html)
    apply_url = urljoin(page_url, apply_m.group(1)) if apply_m else ""

    company_url = ""

    posted_date = _date_normalize(last_m.group(1) if last_m else None)
    deadline = _date_normalize(closing_m.group(1) if closing_m else None)

    return DetailData(
        title=title,
        company=clean_text(company_m.group(1)) if company_m else "",
        description=description,
        posted_date=posted_date,
        deadline=deadline,
        apply_url=apply_url,
        company_url=company_url,
        contact_email=contact_email,
        contact_phone=contact_phone,
        location=clean_text(location_m.group(1)) if location_m else "",
    )


# ----------------------------------------------------------------- adapter class


def _listing_from_card(card: Card) -> Listing:
    """Degraded listing when the detail page could not be used."""
    return Listing(
        title=card.title,
        company=card.company,
        location=card.location,
        url=card.url,
        employment_type=card.employment_type,
    )


def _merge(card: Card, detail: DetailData) -> Listing:
    """Card carries what the grid shows; detail overrides with JSON-LD truth."""
    return Listing(
        title=detail.title or card.title,
        company=detail.company or card.company,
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


class KariyerNetAdapter(SourceAdapter):
    id = "kariyernet"

    def __init__(
        self,
        http,
        log=None,
        db=None,
        settings=None,
        rules: RelevanceRules | None = None,
        now=utc_now,
        shuffle=random.shuffle,
    ) -> None:
        super().__init__(http, log=log)
        # Both optional: without them every search is sent each run (tests).
        self.db = db
        self.searches = settings.searches if settings is not None else ()
        self.rules = rules
        self._now = now
        self.pacer = SearchPacer(
            self.id,
            db if settings is not None else None,
            max_searches=settings.max_searches_per_run if settings is not None else 0,
            cooldown_hours=settings.cooldown_hours if settings is not None else 0,
            now=now,
            shuffle=shuffle,
        )
        self._details_blocked = False
        self._details_fetched = 0
        self._details_skipped = 0

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        """Return listings matching the configured keywords and locations."""
        if not keywords:
            raise SourceError("no keywords configured (config: keywords)")

        self.pacer.start_run()
        self._details_blocked = False
        self._details_fetched = 0
        self._details_skipped = 0
        self.skip_expiry = False
        until = self.pacer.blocked_until()
        if until is not None:
            # Asking again while refused can only prolong it.
            self.skip_expiry = True
            self.report_problem(
                f"Kariyer.net refused an earlier run; not contacting it until {local_time(until)}. "
                "Stored listings are kept."
            )
            return []

        cards = self._search_cards(keywords, locations)
        listings: list[Listing] = []
        dropped = 0
        ordered = list(cards.values())
        if self.rules is not None:
            ordered.sort(key=lambda card: -score(card.title, rules=self.rules).score)
        for card in ordered:
            # Judge by the card first, so full-time roles cost no detail request.
            # A card with no parsed title is judged after its detail is loaded.
            if card.title and not has_internship_signal(card.title, card.employment_type):
                dropped += 1
                continue
            listing = self._detail_listing(card)
            if not card.title and not has_internship_signal(
                listing.title, listing.employment_type
            ):
                dropped += 1
                continue
            listings.append(listing)

        if self._details_skipped:
            self.log(
                f"{self._details_skipped} card(s) stored without opening their page "
                f"(off-topic title, or over {MAX_DETAILS_PER_RUN} pages this run)",
                "info",
            )
        self.log(
            f"{len(cards)} raw card(s), {dropped} dropped as non-internship, "
            f"{len(listings)} kept",
            "info" if listings else "warning",
        )
        return listings

    def _search_cards(self, keywords: list[str], locations: list[str]) -> dict[str, Card]:
        """Send this run's share of the searches; cards keyed by URL.

        A refusal (403/429) ends the run's requests and starts the cooldown.
        Cards found before it are kept; without any, SourceError is raised.
        """
        cards: dict[str, Card] = {}
        try:
            all_pairs = self._all_searches(keywords, locations)
        except SourceError as exc:
            self._note_block(exc)
            raise
        pairs = self.pacer.pick(all_pairs)
        narrowed = len(pairs) < len(all_pairs)
        if narrowed:
            self.skip_expiry = True  # postings only the other searches find may be open
            self.log(
                f"kariyernet: sending {len(pairs)} of {len(all_pairs)} searches this run "
                "(kariyernet.max_searches_per_run), the longest-waiting ones first",
                "info",
            )
        saw_empty_state = False
        try:
            for keyword, city_id in pairs:
                try:
                    html = self._search_page(keyword, city_id)
                except SourceError as exc:
                    self.pacer.failed((keyword, city_id))
                    blocked = self._note_block(exc)
                    if not (blocked and cards):
                        raise
                    self.skip_expiry = True
                    self.report_problem(f"stopped after a refusal, earlier results kept: {exc}")
                    break
                self.pacer.completed((keyword, city_id))
                saw_empty_state = saw_empty_state or bool(_EMPTY_STATE_RE.search(html))
                found = parse_search_cards(html)
                fresh = sum(1 for card in found if card.url not in cards)
                for card in found:
                    cards.setdefault(card.url, card)
                self.log(
                    f"query {keyword!r} city {city_id or 'any'}: {len(found)} card(s), {fresh} new",
                    "info",
                )
        finally:
            self.pacer.save(all_pairs)

        if not cards and not (narrowed and saw_empty_state):
            raise SourceError(
                "0 results for every keyword - page structure changed, "
                "site blocked us, or keywords/cities are too narrow"
            )
        return cards

    def _all_searches(self, keywords: list[str], locations: list[str]) -> list[tuple[str, str]]:
        """Every (keyword, city id) this source may send, over several runs.

        One request per city id: a single `ct` is the only form seen on the site.
        """
        if not self.searches:
            city_ids = self._resolve_cities(keywords[0], locations)
            return [(keyword, city_id) for keyword in keywords for city_id in city_ids or [""]]
        by_city: dict[str, list[str]] = {}
        for keyword, city in self.searches:
            by_city.setdefault(city, []).append(keyword)
        # A city without an id is reported and left out, not searched nationwide.
        return [
            (keyword, city_id)
            for city, terms in by_city.items()
            for city_id in self._resolve_cities(terms[0], [city])
            for keyword in terms
        ]

    def _note_block(self, exc: SourceError) -> bool:
        """Whether the site refused us; if so, no more requests until the cooldown ends."""
        if not (isinstance(exc, HttpStatusError) and exc.status_code in BLOCK_STATUSES):
            return False
        self._details_blocked = True
        until = self.pacer.start_cooldown()
        if until is not None:
            self.log(
                f"kariyernet: refused (HTTP {exc.status_code}) - not contacting the site again "
                f"until {local_time(until)} ({self.pacer.cooldown_hours:g} h cooldown)",
                "warning",
            )
        return True

    def _search_page(self, keyword: str, city_id: str = "") -> str:
        params = [(SEARCH_KEYWORD_PARAM, keyword)]
        if city_id:
            params.append((SEARCH_CITY_PARAM, city_id))
        try:
            return self.http.get(SEARCH_URL, params=params, no_retry=BLOCK_STATUSES).text
        except HttpStatusError as exc:
            raise HttpStatusError(f"{keyword}: {exc}", exc.status_code) from exc
        except SourceError as exc:
            raise SourceError(f"{keyword}: {exc}") from exc

    def _resolve_cities(self, keyword: str, locations: list[str]) -> list[str]:
        """City ids for the configured cities; a city without one is reported.

        Only cities missing from CITY_IDS cost a request: their id is looked up
        on an unfiltered result page.
        """
        cities = [name for name in locations or [] if name and name.strip()]
        ids = [city_id for name in cities for city_id in CITY_IDS.get(fold(name), ())]
        unknown = [name for name in cities if fold(name) not in CITY_IDS]
        if unknown:
            found, unmatched = match_cities(unknown, parse_city_map(self._search_page(keyword)))
            ids += found
            if unmatched:
                self.report_problem("no city id, so not searched: " + ", ".join(unmatched))
        ids = list(dict.fromkeys(ids))
        if ids:
            self.log(f"city filter applied: {len(ids)} city id(s)", "info")
        elif cities:
            self.log("no configured city has an id; searching without a city filter", "warning")
        return ids

    def _detail_listing(self, card: Card) -> Listing:
        if self._details_blocked:
            return _listing_from_card(card)
        # Once the stored deadline has passed, look again: it may have been extended.
        if self.db is not None and self.db.has_description_for_url(
            card.url, open_on=self._now().date().isoformat()
        ):
            return _listing_from_card(card)  # the upsert keeps the stored details
        if self.rules is not None:
            if (
                self._details_fetched >= MAX_DETAILS_PER_RUN
                or not can_be_relevant(card.title, self.rules)
            ):
                self._details_skipped += 1
                return _listing_from_card(card)
            self._details_fetched += 1
        try:
            response = self.http.get(card.url, no_retry=BLOCK_STATUSES)
        except SourceError as exc:
            self._note_block(exc)
            self.log(
                f"detail fetch failed, storing card data only: {card.url} ({exc})",
                "warning",
            )
            return _listing_from_card(card)
        detail = parse_detail(response.text, str(response.url))
        if detail is None:
            self.log(
                f"no parseable detail content, storing card data only: {card.url}",
                "warning",
            )
            return _listing_from_card(card)
        return _merge(card, detail)


__all__ = [
    "BASE_URL",
    "Card",
    "DetailData",
    "KariyerNetAdapter",
    "extract_contacts",
    "html_to_text",
    "match_cities",
    "parse_city_map",
    "parse_detail",
    "parse_search_cards",
]