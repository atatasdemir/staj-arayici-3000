"""Koç Kariyerim adapter (https://www.kockariyerim.com) - jobs of every Koç Group company.

One adapter covers Ford Otosan, Tofaş, Tüpraş, Otokar, TürkTraktör, Arçelik/Beko
and the rest of the group: their own career pages link here for open
positions (verified live Dec 2026 from Otokar's and TürkTraktör's pages).

Site facts (verified live in a browser, Dec 2026):

- robots.txt: ``Disallow: /switch`` only; job pages are allowed.
- Terms: only a KVKK notice and a cookie notice are linked; no terms of use
  or scraping clause was found, so the adapter ships DISABLED by default
  (``DEFAULT_SOURCES``) like the other unverifiable sources - enable knowingly.
- The list is server-rendered HTML at ``/jobAd/list``, 18 cards a page,
  paginated with ``?pageIndex=N`` (follow the ``rel="next"`` link, which keeps
  the filters). ``jobAdTypes=4`` is the "Staj" type filter, applied
  server-side (``jobAdTypes=1`` "Sürekli-Ofis" returned 39 of 40 ads, ``=4``
  returned 0 when no internship was open). ``#totalJobAdCount`` holds the
  total; an empty result is that count at 0 plus a "henüz yayınlanmamış" box.
- Cards: ``div.c-kt-portlet`` > ``.inner-frame``; title ``h4.portlet__body-header``,
  company short name ``p.portlet__body-paragraph``, location
  ``label.portlet__body-label_location`` ("Bursa/ Türkiye", may be empty),
  detail link ``a[href^="/jobAd/"]`` (slug + GUID).
- Detail pages have no JSON-LD: ``h1.job-title`` ("<title>, <city> | Koç
  Kariyerim"), ``.job-company``, ``.job-location``, ``.job-ad_end-date-value``
  (dd.mm.yyyy deadline), and ``h2.job-description-title`` +
  ``div.job-description-raw`` pairs for the text. "Başvur" opens a login
  modal: never followed; ``apply_url`` is the detail page.
- The detail page names the recruiter ("İlan Sorumlusu"); that is a person's
  name, not a contact channel, and is never stored.

Search strategy: the Staj-type list first, then the full list with an
internship signal required in the title (an internship posted under another
type is still found). Usually 4-5 requests a run.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from internhunt.sources.base import (
    HttpClient,
    Listing,
    SourceAdapter,
    SourceError,
    has_internship_signal,
)
from internhunt.sources.youthside import is_country_level_location, parse_tr_date

BASE_URL = "https://www.kockariyerim.com"
LIST_URL = f"{BASE_URL}/jobAd/list"
STAJ_TYPE = "4"  # "Staj" checkbox data-value in the list filter
MAX_PAGES = 10  # safety net; the whole site had 3 pages in Dec 2026

_TITLE_SUFFIX_RE = re.compile(r"\s*\|\s*Koç Kariyerim\s*$", re.I)
_WS_RE = re.compile(r"\s+")


def _text(node) -> str:
    return _WS_RE.sub(" ", node.get_text(" ", strip=True)).strip() if node else ""


def _fold(value: str) -> str:
    import unicodedata

    value = (value or "").replace("\u0130", "I").replace("\u0131", "i")
    folded = unicodedata.normalize("NFKD", value)
    return "".join(c for c in folded if not unicodedata.combining(c)).casefold()


def parse_list(html: str, page_url: str = LIST_URL) -> tuple[list[dict], int | None, str | None]:
    """(cards, total count or None when the marker is missing, next page URL)."""
    soup = BeautifulSoup(html, "html.parser")
    total_node = soup.select_one("#totalJobAdCount")
    total = None
    if total_node is not None:
        digits = re.sub(r"\D", "", total_node.get_text())
        total = int(digits) if digits else None
    cards: list[dict] = []
    for frame in soup.select(".inner-frame"):
        link = frame.select_one('a[href*="/jobAd/"]')
        title = _text(frame.select_one("h4.portlet__body-header"))
        if link is None or not title:
            continue
        location = _text(frame.select_one("label.portlet__body-label_location"))
        cards.append(
            {
                "title": title,
                "company": _text(frame.select_one("p.portlet__body-paragraph")),
                "location": re.sub(r"\s*/\s*", ", ", location).strip(", "),
                "url": urljoin(page_url, link["href"]),
            }
        )
    next_link = soup.select_one('a[rel="next"][href]')
    next_url = urljoin(page_url, next_link["href"]) if next_link else None
    return cards, total, next_url


def parse_detail(html: str) -> dict:
    """Fields from a /jobAd/<slug>/<guid> page; missing ones are empty strings."""
    soup = BeautifulSoup(html, "html.parser")
    title = _text(soup.select_one("h1.job-title"))
    title = _TITLE_SUFFIX_RE.sub("", title)
    location = _text(soup.select_one(".job-location"))
    # The h1 appends ", <city>"; drop it when it repeats the location's city.
    city = location.split(",")[0].strip()
    if city and title.endswith(f", {city}"):
        title = title[: -len(city) - 2].strip()
    parts: list[str] = []
    for heading in soup.select("h2.job-description-title"):
        body = heading.find_next_sibling("div", class_="job-description-raw")
        head = _text(heading)
        if head:
            parts.append(head)
        if body is not None:
            for item in body.find_all(["p", "li"]):
                line = _text(item)
                if line:
                    parts.append(("- " if item.name == "li" else "") + line)
    return {
        "title": title,
        "company": _text(soup.select_one(".job-company")),
        "location": location,
        "deadline": parse_tr_date(_text(soup.select_one(".job-ad_end-date-value"))),
        "description": "\n".join(parts),
    }


def city_ok(location: str, cities: list[str]) -> bool:
    wanted = [_fold(c) for c in cities if c and c.strip()]
    if not wanted or not location or is_country_level_location(location):
        return True
    folded = _fold(location)
    return any(city in folded for city in wanted)


class KocKariyerimAdapter(SourceAdapter):
    id = "kockariyerim"

    def __init__(self, http: HttpClient, log=None, companies: list[str] | None = None) -> None:
        super().__init__(http, log=log)
        # Optional: only these companies (card short names, e.g. "Tofaş").
        self.companies = [c for c in (companies or []) if c and c.strip()]

    def _walk(self, first_url: str, label: str) -> tuple[list[dict], bool]:
        """All cards of one list, following rel=next. Returns (cards, complete)."""
        cards: list[dict] = []
        url: str | None = first_url
        pages = 0
        while url and pages < MAX_PAGES:
            try:
                response = self.http.get(url)
            except SourceError as exc:
                if pages == 0:
                    raise
                self.log(f"kockariyerim: {label} page {pages + 1} failed, keeping earlier pages ({exc})", "warning")
                return cards, False
            page_cards, total, next_url = parse_list(response.text, str(response.url))
            if total is None and not page_cards:
                raise SourceError(
                    f"kockariyerim: no job count and no cards on {url} - page structure changed"
                )
            cards.extend(page_cards)
            pages += 1
            url = next_url
        return cards, True

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        self.skip_expiry = False
        staj_cards, staj_complete = self._walk(f"{LIST_URL}?jobAdTypes={STAJ_TYPE}", "Staj list")
        all_cards, all_complete = self._walk(LIST_URL, "full list")
        self.skip_expiry = not (staj_complete and all_complete)

        signal_cards = [c for c in all_cards if has_internship_signal(c["title"])]
        self.log(
            f"kockariyerim: {len(staj_cards)} card(s) of type Staj, {len(signal_cards)} of "
            f"{len(all_cards)} in the full list with an internship title",
            "info",
        )
        for card in staj_cards:
            card["staj_type"] = True
        merged: dict[str, dict] = {}
        for card in staj_cards + signal_cards:
            merged.setdefault(card["url"], card)
        if not merged:
            self.log(
                "kockariyerim: no internship postings open on Koç Kariyerim right now "
                f"({len(all_cards)} other job ad(s) listed)",
                "info",
            )
            return []

        wanted = {_fold(c) for c in self.companies}
        listings: list[Listing] = []
        dropped_company = dropped_city = 0
        for card in merged.values():
            if wanted and _fold(card["company"]) not in wanted:
                dropped_company += 1
                continue
            if not city_ok(card["location"], locations):
                dropped_city += 1
                continue
            listings.append(self._to_listing(card))
        if dropped_company:
            self.log(f"kockariyerim: dropped {dropped_company} card(s) from other companies", "info")
        if dropped_city:
            self.log(
                f"kockariyerim: dropped {dropped_city} card(s) outside the configured cities "
                f"({', '.join(locations)})",
                "info",
            )
        self.log(f"kockariyerim: {len(listings)} listing(s) kept", "info")
        return listings

    def _to_listing(self, card: dict) -> Listing:
        detail: dict = {}
        try:
            detail = parse_detail(self.http.get(card["url"]).text)
        except SourceError as exc:
            self.log(f"kockariyerim: detail failed, storing card data only: {card['url']} ({exc})", "warning")
        return Listing(
            # Card fields keep the dedupe key stable; detail fills the rest.
            title=card["title"] or detail.get("title", ""),
            company=card["company"] or detail.get("company", ""),
            location=card["location"] or detail.get("location", ""),
            url=card["url"],
            apply_url=card["url"],
            deadline=detail.get("deadline"),
            employment_type="Staj" if card.get("staj_type") or has_internship_signal(card["title"]) else "",
            description=detail.get("description", ""),
        )


__all__ = ["KocKariyerimAdapter", "parse_detail", "parse_list", "city_ok"]
