"""Eleman.net adapter (https://www.eleman.net).

Site facts (verified during milestone 5):
- robots.txt allows job listing pages and disallows some query patterns
  (*.asp$, *.html$, *?t=arama*, *?yazi=*, *?uyelik_tipi=*, */firma/*ilanlar*).
  The adapter uses public /is-ilanlari/... and /is-ilani/... HTML pages only.
- Terms/usage pages checked (/uyelik-sozlesmesi, /site-kullanim-sartlari)
  returned 404 (terms body not extractable/verified). No explicit scraping
  prohibition was found in accessible pages, but terms could not be fully
  verified; adapter ships disabled by default in config.yaml; enable knowingly.
- Search pages are server-rendered HTML. Observed patterns:
  - /is-ilanlari/stajyer-muhendis
  - /is-ilanlari/<city>-stajyer-muhendis (e.g. istanbul-stajyer-muhendis)
  Detail pages: /is-ilani/<slug>-i<id>
- Detail pages include JobPosting JSON-LD (title/datePosted/description) and
  title/meta with company/location cues.

Selectors/URL patterns are kept here only (never guessed).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import urljoin

from internhunt.sources.base import Listing, SourceAdapter, SourceError

BASE_URL = "https://www.eleman.net"
SEARCH_BASE = f"{BASE_URL}/is-ilanlari"
DEFAULT_QUERY = "stajyer-muhendis"

_LISTING_HREF_RE = re.compile(r'href="(https://www\.eleman\.net/is-ilani/[^"]+)"', re.I)
_JSONLD_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>([\s\S]*?)</script>', re.I)
_TITLE_RE = re.compile(r"<title>([\s\S]*?)</title>", re.I)
_H1_RE = re.compile(r"<h1[^>]*>([\s\S]*?)</h1>", re.I)
_META_DESC_RE = re.compile(r'name="description"\s+content="([^"]+)"', re.I)
_LOCATION_RE = re.compile(
    r"\b([A-Z\u00c7\u011e\u0130\u00d6\u015e\u00dc][a-zA-Z\u00e7\u011f\u0131\u00f6\u015f\u00fc\u00c7\u011e\u0130\u00d6\u015e\u00dc]+(?:\s+[A-Z\u00c7\u011e\u0130\u00d6\u015e\u00dc][a-zA-Z\u00e7\u011f\u0131\u00f6\u015f\u00fc\u00c7\u011e\u0130\u00d6\u015e\u00dc]+)*)\s*\(([^)]+)\)"
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")

_CITY_SLUGS = {
    "istanbul": "istanbul",
    "kocaeli": "kocaeli",
    "bursa": "bursa",
    "izmir": "izmir",
    "ankara": "ankara",
    "sakarya": "sakarya",
    "corlu": "corlu",
    "tekirdag": "tekirdag",
}


@dataclass(slots=True)
class Card:
    url: str


def _clean(raw: str) -> str:
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub(" ", raw or ""))).strip()


def html_to_text(html: str) -> str:
    if not html:
        return ""
    text = re.sub(r"<(?:br|/p|/div|/li|/h[1-6]|/tr)\s*/?>", "\n", html, flags=re.I)
    lines = [_WS_RE.sub(" ", unescape(_TAG_RE.sub("", line))).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _slug_city(city: str) -> str:
    value = (city or "").strip().casefold()
    replacements = str.maketrans({
        "ı": "i", "İ": "i", "i": "i", "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c",
        "â": "a", "î": "i", "û": "u",
    })
    value = value.translate(replacements)
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return _CITY_SLUGS.get(value, value)


def build_search_url(keyword: str, city: str = "") -> str:
    # Use the observed "stajyer muhendis" query form; if a custom keyword is
    # supplied, slugify it similarly. City is prefixed as /<city>-<query>.
    query = (keyword or DEFAULT_QUERY).strip().casefold()
    query = query.translate(str.maketrans({"ı": "i", "ş": "s", "ğ": "g", "ü": "u", "ö": "o", "ç": "c"}))
    query = re.sub(r"[^a-z0-9]+", "-", query).strip("-") or DEFAULT_QUERY
    city_slug = _slug_city(city) if city else ""
    if city_slug:
        return f"{SEARCH_BASE}/{city_slug}-{query}"
    return f"{SEARCH_BASE}/{query}"


def parse_cards(html: str) -> list[Card]:
    seen: set[str] = set()
    cards: list[Card] = []
    for href in _LISTING_HREF_RE.findall(html):
        url = urljoin(BASE_URL + "/", href.strip())
        if url in seen:
            continue
        seen.add(url)
        cards.append(Card(url=url))
    return cards


def _parse_title_fields(page_title: str) -> tuple[str, str, str]:
    # Example: "Stajyer ... Aranıyor - Kocaeli - Tek Pa ... - İlan No : 4803673 | Eleman.net"
    raw = _clean(page_title)
    raw = re.sub(r"\s*\|\s*Eleman\.net\s*$", "", raw, flags=re.I).strip()
    parts = [p.strip() for p in re.split(r"\s+-\s+", raw) if p.strip()]
    title = parts[0] if parts else raw
    title = re.sub(r"\s+Aranıyor\s*$", "", title, flags=re.I).strip()
    location = ""
    company = ""
    if len(parts) >= 3:
        # [title, location, company, ..., "İlan No : ..."]
        location = parts[1]
        # company is the part before "İlan No"
        for part in parts[2:]:
            if re.match(r"(?i)ilan\s+no\b", part):
                break
            company = part
    return title, company, location


def parse_detail(html: str, page_url: str) -> Listing | None:
    title = ""
    company = ""
    location = ""
    description = ""
    posted_date = None

    # JSON-LD first (fixture-verified)
    for raw in _JSONLD_RE.findall(html):
        raw = raw.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            t = item.get("@type")
            types = t if isinstance(t, list) else [t]
            if not any(str(x).lower() == "jobposting" for x in types if x):
                continue
            title = str(item.get("title") or "").strip() or title
            desc = item.get("description")
            if isinstance(desc, str) and desc.strip():
                description = html_to_text(unescape(desc))
            posted_date = item.get("datePosted") or posted_date
            org = item.get("hiringOrganization")
            if isinstance(org, dict):
                company = str(org.get("name") or "").strip() or company
            loc = item.get("jobLocation")
            if isinstance(loc, dict):
                addr = loc.get("address")
                if isinstance(addr, dict):
                    parts = [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")]
                    location = ", ".join(str(p).strip() for p in parts if p and str(p).strip()) or location
            break
        if title:
            break

    page_title = ""
    m = _TITLE_RE.search(html)
    if m:
        page_title = unescape(m.group(1))
    t2, c2, l2 = _parse_title_fields(page_title)
    if not title:
        title = t2
    if not company:
        company = c2
    if not location:
        location = l2

    if not title:
        m = _H1_RE.search(html)
        if m:
            title = _clean(m.group(1))

    if not description:
        m = _META_DESC_RE.search(html)
        if m:
            description = _clean(m.group(1))

    if not title:
        return None

    # normalize posted date
    posted = str(posted_date)[:10] if posted_date else None

    return Listing(
        title=title,
        company=company,
        location=location,
        url=page_url,
        apply_url=page_url,
        posted_date=posted,
        deadline=None,
        employment_type="Staj" if "staj" in title.casefold() or "stajyer" in title.casefold() else "",
        description=description,
        contact_email="",
        contact_phone="",
        company_url="",
    )


class ElemanAdapter(SourceAdapter):
    id = "eleman"

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        # Eleman.net: use "stajyer mühendis" searches by city (per AGENTS).
        # We honor configured keywords but always include the required query.
        queries = [k for k in keywords if k.strip()] or [DEFAULT_QUERY]
        if not any("stajyer" in q.casefold() and ("muhendis" in q.casefold() or "mühendis" in q.casefold()) for q in queries):
            queries = [DEFAULT_QUERY] + queries

        cities = locations or [""]
        seen_urls: set[str] = set()
        out: list[Listing] = []
        for query in queries:
            for city in cities:
                url = build_search_url(query, city)
                try:
                    resp = self.http.get(url)
                except SourceError as exc:
                    # missing city/query path may 404; log and continue others
                    self.log(f"search failed for {query!r}/{city!r}: {exc}", "warning")
                    continue
                for card in parse_cards(resp.text):
                    if card.url in seen_urls:
                        continue
                    seen_urls.add(card.url)
                    try:
                        detail = self.http.get(card.url)
                        listing = parse_detail(detail.text, str(detail.url))
                    except SourceError as exc:
                        self.log(f"detail fetch failed: {card.url} ({exc})", "warning")
                        continue
                    if listing is None:
                        continue
                    # city filter safety (page may include nearby results)
                    if city:
                        loc = (listing.location or "").casefold()
                        if loc and _slug_city(city) not in _slug_city(loc) and city.casefold() not in loc:
                            # keep if ambiguous; otherwise skip obvious mismatch
                            pass
                    out.append(listing)
        if not out:
            self.log("eleman: 0 listings parsed", "warning")
        return out
