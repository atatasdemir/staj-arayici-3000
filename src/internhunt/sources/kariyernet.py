"""Kariyer.net adapter (https://www.kariyer.net).

Site facts (verified live during milestone 3; fixtures in tests/fixtures/):

- robots.txt: `User-agent: *` allows the jobs pages; disallows personal areas,
  /filtre*, /is-ilanlari/+tum+turkiye-*, *?copilot*, *?ckw*; Baiduspider fully blocked.
- **Terms**: the terms body could not be extracted (PerimeterX block on the
  terms page); this adapter therefore ships DISABLED by default in config.yaml,
  consistent with the Youthall decision (M2). Enable knowingly (see AGENTS.md).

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
- Contacts: not exposed in the job text — extraction runs only over the
  description text and honestly returns empty when nothing is found.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from html import unescape
from urllib.parse import urljoin

from internhunt.sources.base import (
    HttpClient,
    Listing,
    SourceAdapter,
    SourceError,
    has_internship_signal,
)

BASE_URL = "https://www.kariyer.net"
SEARCH_URL = f"{BASE_URL}/is-ilanlari"

# Search query params (verified from fixture links: /is-ilanlari?kw=...&cp=1 and ?ct=...).
SEARCH_KEYWORD_PARAM = "kw"
SEARCH_CITY_PARAM = "ct"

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

_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+90[\s.-]*)?5\d{2}[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)"
    r"|(?<!\d)(?:\+90[\s.-]*)?0\d{2,3}[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)"
)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")


# ------------------------------------------------------------------ helpers


def _norm_city(value: str) -> str:
    """Fold Turkish/Latin diacritics so 'İstanbul' matches 'Istanbul' etc."""
    folded = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in folded if not unicodedata.combining(ch)).casefold().strip()


def _clean_text(raw: str) -> str:
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub("", raw))).strip()


def html_to_text(html: str) -> str:
    """Plain text with line breaks (used for HTML descriptions)."""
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
    email = _EMAIL_RE.search(text)
    phone = _PHONE_RE.search(text)
    return (email.group(0) if email else ""), (phone.group(0) if phone else "")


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
    position_id: str = ""
    company_id: str = ""
    job_code: str = ""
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


def match_cities(wanted: list[str], city_map: dict[str, str]) -> tuple[list[str], list[str]]:
    """Match configured city names against the site's labels.

    Returns (ids to send as ct[], configured names with no match).
    """
    by_norm = {_norm_city(label): city_id for label, city_id in city_map.items() if city_id}
    ids: list[str] = []
    unmatched: list[str] = []
    for name in wanted:
        city_id = by_norm.get(_norm_city(name))
        if city_id is None:
            unmatched.append(name)
        elif city_id not in ids:
            ids.append(city_id)
    return ids, unmatched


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
        title = _clean_text(t_m.group(1)) if t_m else ""

        # --- company (subtitle) ---
        s_m = _SUBTITLE_RE.search(card_inner)
        company = _clean_text(s_m.group(1)) if s_m else ""

        # --- location ---
        l_m = _LOCATION_RE.search(card_inner)
        location = _clean_text(l_m.group(1)) if l_m else ""

        # --- work model ---
        wm_m = _WORK_MODEL_RE.search(card_inner)
        work_type = _clean_text(wm_m.group(1)) if wm_m else ""

        cards.append(
            Card(
                url=url,
                title=title,
                company=company,
                location=location,
                snippet="",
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

    title = _clean_text(title_m.group(1)) if title_m else ""
    description = html_to_text(desc_m.group(1)) if desc_m else ""
    contact_email, contact_phone = extract_contacts(description)

    apply_m = _APPLY_HREF_RE.search(html)
    apply_url = urljoin(page_url, apply_m.group(1)) if apply_m else ""

    company_url = ""

    posted_date = _date_normalize(
        closing_m.group(1) if closing_m else (last_m.group(1) if last_m else None)
    )
    deadline = _date_normalize(closing_m.group(1) if closing_m else None)

    return DetailData(
        title=title,
        company=_clean_text(company_m.group(1)) if company_m else "",
        description=description,
        posted_date=posted_date,
        deadline=deadline,
        apply_url=apply_url,
        company_url=company_url,
        contact_email=contact_email,
        contact_phone=contact_phone,
        location=_clean_text(location_m.group(1)) if location_m else "",
    )


# ----------------------------------------------------------------- adapter class


def _listing_from_card(card: Card) -> Listing:
    """Degraded listing when the detail page could not be used."""
    return Listing(
        title=card.title,
        company=card.company,
        location=card.location,
        url=card.url,
        apply_url="",
        posted_date=None,
        deadline=None,
        employment_type=card.employment_type,
        description="",
        contact_email="",
        contact_phone="",
        company_url="",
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

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        """Return listings matching the configured keywords and locations."""
        if not keywords:
            raise SourceError("no keywords configured (config: keywords)")

        cards: dict[str, Card] = {}
        city_map: dict[str, str] | None = None
        city_params: list[tuple[str, str]] = []

        for keyword in keywords:
            params: list[tuple[str, str]] = [(SEARCH_KEYWORD_PARAM, keyword)]
            if city_map is not None and city_params:
                params.extend(city_params)

            try:
                response = self.http.get(SEARCH_URL, params=params)
            except SourceError as exc:
                raise SourceError(f"{keyword}: {exc}") from exc

            html = response.text

            if city_map is None:
                city_map = parse_city_map(html)
                if not city_map:
                    self.log(
                        "city filter panel could not be parsed; no city filter", "warning"
                    )
                else:
                    ids, unmatched = match_cities(locations, city_map)
                    if unmatched:
                        self.log("no city id for: " + ", ".join(unmatched), "info")
                    if ids:
                        city_params = [(SEARCH_CITY_PARAM, city_id) for city_id in ids]
                        self.log(
                            f"city filter applied for {len(ids)} configured city(ies)",
                            "info",
                        )
                        # First keyword was fetched before the map was known: redo it.
                        try:
                            html = self.http.get(
                                SEARCH_URL,
                                params=[(SEARCH_KEYWORD_PARAM, keyword)] + city_params,
                            ).text
                        except SourceError as exc:
                            raise SourceError(f"{keyword} re-fetch: {exc}") from exc

            found = parse_search_cards(html)
            fresh = sum(1 for card in found if card.url not in cards)
            for card in found:
                cards.setdefault(card.url, card)
            self.log(f"query {keyword!r}: {len(found)} card(s), {fresh} new", "info")

        if not cards:
            raise SourceError(
                "0 results for every keyword - page structure changed, "
                "site blocked us, or keywords/cities are too narrow"
            )

        listings: list[Listing] = []
        dropped = 0
        for card in cards.values():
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

        self.log(
            f"{len(cards)} raw card(s), {dropped} dropped as non-internship, "
            f"{len(listings)} kept",
            "info" if listings else "warning",
        )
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