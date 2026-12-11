"""Anbean Kampus adapter (https://anbeankampus.co).

Site facts (verified during milestone 5):
- robots.txt allows public listing pages (/ilanlar/, /ilanlar/staj-ilanlari/ etc.)
  and disallows /panel, /accounts/, /api/comment/list, /blog/api/* and other
  internal endpoints. The adapter uses only public listing/detail pages.
- Terms/kullanim kosullari pages checked returned 404 (terms body not
  extractable/verified). No explicit scraping prohibition was found in the
  accessible pages, but terms could not be fully verified; adapter ships
  disabled by default in config.yaml and should be enabled knowingly.
- Listing pages are server-rendered HTML. Internship list:
  https://anbeankampus.co/ilanlar/staj-ilanlari/
  The list is paginated with `?page=N` (6 pages / 120 cards observed live);
  the adapter walks every page until one adds nothing new.
- Cards expose onclick location.href to detail page, title (h6 title attr),
  type and "Son Basvuru" date text, and a disabled/active apply button.
  A card whose apply button reads "Basvurular Tamamlandi" is closed and is
  skipped (live check: every card on the first pages can be closed - that is a
  real "0 open listings", not a selector failure, and is logged as such).
- Detail pages expose og:title/og:description/og:url, title includes
  "Son Basvuru Tarihi: DD.MM.YYYY" (fixture-verified), and an apply link.

Selectors/URL patterns are kept here only (never guessed).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from urllib.parse import urljoin

from internhunt.sources.base import Listing, SourceAdapter, SourceError, keyword_hit

BASE_URL = "https://anbeankampus.co"
LISTING_URL = f"{BASE_URL}/ilanlar/staj-ilanlari/"

_CARD_BLOCK_RE = re.compile(
    r'<div[^>]*class="[^"]*joblistings-jobItem[^"]*"[\s\S]*?</button>\s*</div>',
    re.I,
)
_HREF_RE = re.compile(r"location\.href='([^']+)'")
_TITLE_RE = re.compile(r'<h6[^>]*title="([^"]+)"', re.I)
_SNIPPET_RE = re.compile(r"<p[^>]*>([\s\S]*?)</p>", re.I)
_TYPE_RE = re.compile(
    r"<span>\s*T[\w\u00fc\u011f\u0131\u015f\u00f6\u00e7]+\s*</span>\s*<span>([^<]+)</span>",
    re.I,
)
_DEADLINE_RE = re.compile(r"Son\s*Ba[\w\u015f]+vuru\s*</span>\s*<span>([^<]+)</span>", re.I)
_CLOSED_RE = re.compile(r"Basvurular\s+Tamamlandi|Ba[\w\u015f]+vurular\s+Tamamland", re.I)

_OG_TITLE_RE = re.compile(r'property="og:title"\s+content="([^"]+)"', re.I)
_OG_DESC_RE = re.compile(r'property="og:description"\s+content="([^"]*)"', re.I)
_OG_URL_RE = re.compile(r'property="og:url"\s+content="([^"]+)"', re.I)
_H1_RE = re.compile(r"<h1[^>]*>([\s\S]*?)</h1>", re.I)
_DEADLINE_TEXT_RE = re.compile(
    r"Son\s*Ba[\w\u015f]+vuru\s*Tarihi\s*:?\s*([0-9]{1,2}[./-][0-9]{1,2}[./-][0-9]{2,4})",
    re.I,
)
_DATE_RE = re.compile(r"([0-9]{1,2})[./-]([0-9]{1,2})[./-]([0-9]{2,4})")
_APPLY_RE = re.compile(r'<a[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>', re.I | re.S)
_DESC_BLOCK_RE = re.compile(
    r'<div[^>]*class="[^"]*(?:joblisting-detail-content-text|detail-content|ilan-detay)[^"]*"[^>]*>([\s\S]*?)</div>',
    re.I,
)
_COMPANY_IMG_ALT_RE = re.compile(r'<img[^>]*alt="([^"]+?)\s+logo"[^>]*>', re.I)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")


@dataclass(slots=True)
class Card:
    url: str
    title: str
    snippet: str = ""
    employment_type: str = ""
    deadline: str | None = None
    closed: bool = False


def _clean(raw: str) -> str:
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub(" ", raw or ""))).strip()


def html_to_text(html: str) -> str:
    if not html:
        return ""
    text = re.sub(r"<(?:br|/p|/div|/li|/h[1-6]|/tr)\s*/?>", "\n", html, flags=re.I)
    lines = [_WS_RE.sub(" ", unescape(_TAG_RE.sub("", line))).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def parse_deadline(value: str | None) -> str | None:
    if not value:
        return None
    raw = _clean(value)
    match = _DATE_RE.search(raw)
    if match:
        day, month, year = match.group(1), match.group(2), match.group(3)
        if len(year) == 2:
            year = "20" + year
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    months = {
        "ocak": 1,
        "subat": 2,
        "\u015fubat": 2,
        "mart": 3,
        "nisan": 4,
        "mayis": 5,
        "may\u0131s": 5,
        "haziran": 6,
        "temmuz": 7,
        "agustos": 8,
        "a\u011fustos": 8,
        "eylul": 9,
        "eyl\u00fcl": 9,
        "ekim": 10,
        "kasim": 11,
        "kas\u0131m": 11,
        "aralik": 12,
        "aral\u0131k": 12,
    }
    match = re.search(
        r"(\d{1,2})\s+([A-Za-z\u00c7\u011e\u0130\u00d6\u015e\u00dc\u00e7\u011f\u0131\u00f6\u015f\u00fc]+)",
        raw,
    )
    if match:
        day = int(match.group(1))
        month = months.get(match.group(2).casefold())
        if month:
            year = datetime.now(timezone.utc).year
            candidate = f"{year:04d}-{month:02d}-{day:02d}"
            try:
                parsed = datetime.strptime(candidate, "%Y-%m-%d").date()
                today = datetime.now(timezone.utc).date()
                if (today - parsed).days > 60:
                    candidate = f"{year + 1:04d}-{month:02d}-{day:02d}"
            except ValueError:
                pass
            return candidate
    return None


def is_past_deadline(deadline: str | None, *, today=None) -> bool:
    if not deadline:
        return False
    try:
        parsed = datetime.strptime(deadline[:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    ref = today or datetime.now(timezone.utc).date()
    return parsed < ref


def _slug_company(url: str) -> str:
    try:
        path = re.sub(r"^https?://[^/]+", "", url)
        parts = [part for part in path.split("/") if part]
        if len(parts) >= 2:
            return parts[0].replace("-", " ").strip().title()
    except Exception:
        pass
    return ""


def parse_cards(html: str) -> list[Card]:
    cards: list[Card] = []
    seen: set[str] = set()
    for block in _CARD_BLOCK_RE.findall(html):
        href_m = _HREF_RE.search(block)
        title_m = _TITLE_RE.search(block)
        if not href_m or not title_m:
            continue
        url = urljoin(BASE_URL + "/", href_m.group(1).strip())
        if url in seen:
            continue
        seen.add(url)
        snippet_m = _SNIPPET_RE.search(block)
        type_m = _TYPE_RE.search(block)
        deadline_m = _DEADLINE_RE.search(block)
        cards.append(
            Card(
                url=url,
                title=_clean(title_m.group(1)),
                snippet=_clean(snippet_m.group(1)) if snippet_m else "",
                employment_type=_clean(type_m.group(1)) if type_m else "",
                deadline=parse_deadline(deadline_m.group(1) if deadline_m else None),
                closed=bool(_CLOSED_RE.search(block)),
            )
        )
    if not cards:
        for match in re.finditer(r"onclick=\"location\.href='([^']+)'\"", html):
            url = urljoin(BASE_URL + "/", match.group(1).strip())
            if url in seen or "/ilanlar/" in url:
                continue
            seen.add(url)
            window = html[match.start() : match.start() + 2000]
            title_m = _TITLE_RE.search(window)
            if not title_m:
                continue
            deadline_m = _DEADLINE_RE.search(window)
            cards.append(
                Card(
                    url=url,
                    title=_clean(title_m.group(1)),
                    deadline=parse_deadline(deadline_m.group(1) if deadline_m else None),
                    closed=bool(_CLOSED_RE.search(window)),
                )
            )
    return cards


def parse_detail(html: str, page_url: str) -> Listing | None:
    og_title = _OG_TITLE_RE.search(html)
    og_desc = _OG_DESC_RE.search(html)
    og_url = _OG_URL_RE.search(html)
    h1 = _H1_RE.search(html)

    title = _clean(h1.group(1)) if h1 else ""
    if not title and og_title:
        title = _clean(og_title.group(1))
        title = re.sub(r"\s*[-|]\s*anbean.*$", "", title, flags=re.I).strip()
    if not title:
        return None

    description = _clean(og_desc.group(1)) if og_desc else ""
    desc_block = _DESC_BLOCK_RE.search(html)
    if desc_block:
        body = html_to_text(desc_block.group(1))
        if len(body) > len(description):
            description = body

    deadline = None
    m_dead = _DEADLINE_TEXT_RE.search(html)
    if m_dead:
        deadline = parse_deadline(m_dead.group(1))
    if not deadline and og_title:
        m2 = _DEADLINE_TEXT_RE.search(og_title.group(1))
        if m2:
            deadline = parse_deadline(m2.group(1))

    url = _clean(og_url.group(1)) if og_url else page_url
    apply_url = ""
    for href, text in _APPLY_RE.findall(html):
        label = _clean(text).casefold()
        if "ba\u015fvur" in label or "basvur" in label or "apply" in label:
            full = urljoin(BASE_URL + "/", href.strip())
            # Prefer a real external/application link over generic club signup.
            if not apply_url:
                apply_url = full
            if "/kulup-basvuru" not in full and "/accounts/" not in full:
                apply_url = full
                break
    if not apply_url or "/kulup-basvuru" in apply_url:
        # No clear external apply link found; use the listing detail URL.
        apply_url = url

    company = ""
    m_logo = _COMPANY_IMG_ALT_RE.search(html)
    if m_logo:
        company = _clean(m_logo.group(1))
        company = re.sub(r"\s*logo\s*$", "", company, flags=re.I).strip()
        if company.casefold() in {"anbean kamp\u00fcs", "anbean kampus"}:
            company = ""
    if not company:
        company = _slug_company(url)

    return Listing(
        title=title,
        company=company,
        location="",
        url=url,
        apply_url=apply_url,
        posted_date=None,
        deadline=deadline,
        employment_type="Staj",
        description=description,
        contact_email="",
        contact_phone="",
        company_url="",
    )


class AnbeanAdapter(SourceAdapter):
    id = "anbean"

    # The internship list is paginated (?page=2 .. ?page=6 observed live); page 1
    # alone hides most of the catalogue. Stop as soon as a page adds nothing new,
    # which also protects against a server that ignores the page parameter.
    MAX_PAGES = 10

    def _page_url(self, page: int) -> str:
        return LISTING_URL if page == 1 else f"{LISTING_URL}?page={page}"

    def _fetch_cards(self) -> dict[str, Card]:
        """Fetch every page of the internship list, keyed by detail URL."""
        merged: dict[str, Card] = {}
        for page in range(1, self.MAX_PAGES + 1):
            try:
                resp = self.http.get(self._page_url(page))
            except SourceError as exc:
                if page == 1:
                    raise
                if "HTTP 404" in str(exc):
                    # No such page = normal end of the paginated list.
                    self.log(f"anbean: end of pagination at page {page}", "info")
                else:
                    self.log(
                        f"anbean: page {page} fetch failed, stopping pagination: {exc}",
                        "warning",
                    )
                break
            page_cards = parse_cards(resp.text)
            if not page_cards:
                break
            fresh = 0
            for card in page_cards:
                if card.url not in merged:
                    merged[card.url] = card
                    fresh += 1
            if fresh == 0:
                break
        return merged

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        # Anbean exposes no server-side keyword/location filters (no documented
        # query params beyond ?page=N); every page of the internship list is
        # fetched, then filtering happens client-side.
        _ = locations
        merged = self._fetch_cards()
        cards = list(merged.values())
        self.log(f"anbean: {len(cards)} raw card(s) parsed from the internship list", "info")
        if not cards:
            self.log(
                "anbean: no cards parsed from listing page - page structure "
                "changed, empty, or the response is blocked",
                "warning",
            )
            return []

        needles = [k.casefold() for k in keywords if k.strip()]
        open_cards = [card for card in cards if not card.closed]
        skipped_closed = len(cards) - len(open_cards)
        live_cards = [card for card in open_cards if not is_past_deadline(card.deadline)]
        skipped_deadline = len(open_cards) - len(live_cards)

        if skipped_closed:
            self.log(f"anbean: skipped {skipped_closed} closed listing(s)", "info")
        if skipped_deadline:
            self.log(f"anbean: skipped {skipped_deadline} past-deadline listing(s)", "info")

        if not live_cards:
            # Not a selector problem: the cards parsed fine, they are just closed.
            self.log(
                f"anbean: all {len(cards)} listing(s) are closed or past their "
                "deadline - the site currently has no open internships",
                "warning",
            )
            return []

        matched = [
            card
            for card in live_cards
            if keyword_hit(needles, f"{card.title} {card.snippet}")
        ]
        if needles and not matched:
            # /ilanlar/staj-ilanlari/ only contains internships already, so a
            # keyword miss must not hide every open listing.
            self.log(
                f"anbean: keyword filter dropped all {len(live_cards)} open "
                "listing(s); keeping them (dedicated staj category page)",
                "warning",
            )
            matched = live_cards

        out: list[Listing] = []
        for card in matched:
            try:
                detail_resp = self.http.get(card.url)
                listing = parse_detail(detail_resp.text, str(detail_resp.url))
            except SourceError as exc:
                self.log(f"detail fetch failed, using card data: {card.url} ({exc})", "warning")
                listing = None
            if listing is None:
                listing = Listing(
                    title=card.title,
                    company=_slug_company(card.url),
                    location="",
                    url=card.url,
                    apply_url=card.url,
                    posted_date=None,
                    deadline=card.deadline,
                    employment_type=card.employment_type or "Staj",
                    description=card.snippet,
                    contact_email="",
                    contact_phone="",
                    company_url="",
                )
            if is_past_deadline(listing.deadline):
                self.log(f"skip past-deadline listing: {listing.title} ({listing.deadline})", "info")
                continue
            if not listing.deadline:
                listing.deadline = card.deadline
            if not listing.description:
                listing.description = card.snippet
            if not listing.employment_type:
                listing.employment_type = card.employment_type or "Staj"
            out.append(listing)

        self.log(
            f"anbean: {len(out)} listing(s) kept of {len(cards)} raw card(s) "
            f"({len(matched)} after keyword filter)",
            "info",
        )
        if not out:
            self.log("anbean: 0 listings after keyword/deadline filtering", "warning")
        return out
