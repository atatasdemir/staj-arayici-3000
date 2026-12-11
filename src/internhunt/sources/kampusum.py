"""Kampusum adapter (https://kampusum.co).

Site facts (verified during milestone 5):
- robots.txt: allows crawling broadly but declares Content-Signal rules
  (search=yes, ai-train=no, ai-input=no). Terms of use page exists
  (/kullanim-sartlari) but contained no explicit scraping prohibition text in
  the accessible body (only general copyright notice). Because automated
  collection is sensitive and content signals restrict AI training/input, this
  adapter ships disabled by default in config.yaml; enable knowingly.
- Listing page (server-rendered): https://kampusum.co/staj-ilanlari
  contains ItemList JSON-LD with job URLs and also HTML links to /is-ilani/... pages.
- Detail pages contain JobPosting JSON-LD (title, description HTML, dates,
  employmentType, hiringOrganization, jobLocation). Some pages include contact
  instructions like "BAŞVURU İÇİN" and Cloudflare-obfuscated emails in
  `data-cfemail` attributes.

Rules (from AGENTS): parse "BAŞVURU İÇİN" lines and employer email; decode
Cloudflare-obfuscated emails from the HTML `data-cfemail` attribute before
storing. Never invent contact info.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import urljoin

from internhunt.sources.base import Listing, SourceAdapter, SourceError, keyword_hit

BASE_URL = "https://kampusum.co"
LISTING_URL = f"{BASE_URL}/staj-ilanlari"

_JSONLD_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>([\s\S]*?)</script>', re.I)
_HREF_RE = re.compile(r'href="(https://kampusum\.co/is-ilani/[^"]+)"', re.I)
_CFEMAIL_ATTR_RE = re.compile(r'data-cfemail="([0-9a-fA-F]+)"', re.I)
_CFEMAIL_ANCHOR_RE = re.compile(
    r'<a[^>]*data-cfemail="([0-9a-fA-F]+)"[^>]*>[\s\S]*?</a>', re.I
)
_MAILTO_RE = re.compile(r'href="mailto:([^"?\s]+)', re.I)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?90[\s.-]?)?(?:0?\d{3})[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}(?!\d)"
)
_BASVURU_LINE_RE = re.compile(
    r"(BA[\u015eS]VURU\s*[I\u0130\u00c7C]?[C\u00c7c\u00e7]?[I\u0130i\u0131]?N\s*:?[\s\S]{0,300})",
    re.I,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\r\f\v]+")


@dataclass(slots=True)
class Card:
    url: str
    title: str = ""


def _clean(raw: str) -> str:
    return _WS_RE.sub(" ", unescape(_TAG_RE.sub(" ", raw or ""))).strip()


def html_to_text(html: str) -> str:
    if not html:
        return ""
    text = re.sub(r"<(?:br|/p|/div|/li|/h[1-6]|/tr)\s*/?>", "\n", html, flags=re.I)
    lines = [_WS_RE.sub(" ", unescape(_TAG_RE.sub("", line))).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def decode_cfemail(encoded: str) -> str:
    """Decode Cloudflare email obfuscation (data-cfemail)."""
    try:
        key = int(encoded[:2], 16)
        return "".join(chr(int(encoded[i : i + 2], 16) ^ key) for i in range(2, len(encoded), 2))
    except Exception:
        return ""


def _replace_cfemails(html: str) -> str:
    def repl_anchor(match: re.Match[str]) -> str:
        decoded = decode_cfemail(match.group(1))
        if not decoded:
            return match.group(0)
        return f'<a href="mailto:{decoded}">{decoded}</a>'

    html = _CFEMAIL_ANCHOR_RE.sub(repl_anchor, html)
    # Replace remaining data-cfemail attributes with a decodable marker.
    html = _CFEMAIL_ATTR_RE.sub(
        lambda m: f'data-cfemail="{m.group(1)}" data-decoded-email="{decode_cfemail(m.group(1))}"',
        html,
    )
    return html


def extract_contacts(html: str, description_text: str = "") -> tuple[str, str, str]:
    """Return (email, phone, basvuru_line). Only from actual page content.

    Never scan unrelated footer/site chrome for emails. Prefer emails/phones that
    appear in a "BASVURU ICIN" line; fall back to decoded mailto/data-cfemail
    values that appear in the description content.
    """
    decoded_html = _replace_cfemails(html)
    text = html_to_text(decoded_html)

    basvuru_lines: list[str] = []
    for m in _BASVURU_LINE_RE.finditer("\n".join([description_text, text])):
        line = _clean(m.group(1))
        line = re.split(r"(?<=[.!?])\s+(?=[A-Z\u00c7\u011e\u0130\u00d6\u015e\u00dc])", line)[0].strip()
        if line and line not in basvuru_lines:
            basvuru_lines.append(line)
    basvuru = " | ".join(basvuru_lines[:2])

    emails: list[str] = []

    def _add_email(value: str) -> None:
        email = (value or "").strip().strip(".;,)")
        if not email or email in emails:
            return
        low = email.lower()
        if "email" in low and "protected" in low:
            return
        # Ignore obvious site footer/contact addresses.
        if low.endswith("@kampusum.co") or low.endswith("@kampusum.com"):
            return
        emails.append(email)

    # 1) Emails inside BASVURU line (highest confidence).
    for m in _EMAIL_RE.finditer(basvuru):
        _add_email(m.group(0))

    # 2) If BASVURU line exists, accept decoded mailto/cfemail values from page.
    if basvuru:
        for m in _MAILTO_RE.finditer(decoded_html):
            _add_email(unescape(m.group(1)))
        for m in re.finditer(r'data-decoded-email="([^"]+)"', decoded_html, re.I):
            _add_email(m.group(1))

    # 3) Otherwise only use emails present in description text (not whole footer).
    if not emails:
        for m in _EMAIL_RE.finditer(description_text or ""):
            _add_email(m.group(0))

    phones: list[str] = []
    for source in (basvuru, description_text):
        for m in _PHONE_RE.finditer(source or ""):
            phone = _clean(m.group(0))
            if phone and phone not in phones:
                phones.append(phone)

    return (emails[0] if emails else ""), (phones[0] if phones else ""), basvuru


# Locations that only name a country (or are empty) cannot be checked against the
# configured city list - rejecting them would throw away every nationwide listing
# (kampusum detail pages report jobLocation as a bare "TR").
_COUNTRY_LABELS = {
    "tr",
    "türkiye",
    "turkiye",
    "turkey",
    "de",
    "almanya",
    "germany",
    "nl",
    "hollanda",
    "netherlands",
    "fr",
    "fransa",
    "france",
    "gb",
    "uk",
    "ingiltere",
    "united kingdom",
    "it",
    "italya",
    "italy",
    "es",
    "ispanya",
    "spain",
    "us",
    "usa",
    "amerika",
    "united states",
    "az",
    "azerbaycan",
    "ru",
    "rusya",
    "romanya",
    "romania",
    "polonya",
    "poland",
    "bulgaristan",
    "bulgaria",
    "gürcistan",
    "georgia",
    "ırak",
    "iran",
    "suriye",
    "kuveyt",
    "katar",
    "suudi arabistan",
}


def is_country_level_location(location: str) -> bool:
    """True when the location names no city, so a city filter must not reject it.

    Handles the three shapes seen live: empty string, a bare ISO country code
    written uppercase ("TR"), and a country name ("Türkiye").
    """
    raw = (location or "").strip()
    if not raw:
        return True
    if raw.casefold() in _COUNTRY_LABELS:
        return True
    # Bare ISO code such as "TR"/"DE": short, alphabetic, uppercase.
    if len(raw) <= 3 and raw.isalpha() and raw.isupper():
        return True
    return False


def _load_jsonld_objects(html: str) -> list[dict]:
    objs: list[dict] = []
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
            if isinstance(item, dict):
                if isinstance(item.get("@graph"), list):
                    objs.extend([g for g in item["@graph"] if isinstance(g, dict)])
                else:
                    objs.append(item)
    return objs


def parse_list_cards(html: str) -> list[Card]:
    cards: list[Card] = []
    seen: set[str] = set()
    for obj in _load_jsonld_objects(html):
        if str(obj.get("@type", "")).lower() != "itemlist":
            continue
        for el in obj.get("itemListElement", []) or []:
            if not isinstance(el, dict):
                continue
            url = str(el.get("url") or "").strip()
            name = str(el.get("name") or "").strip()
            if not url:
                continue
            url = urljoin(BASE_URL + "/", url)
            if url in seen:
                continue
            seen.add(url)
            cards.append(Card(url=url, title=name))
    for href in _HREF_RE.findall(html):
        url = urljoin(BASE_URL + "/", href.strip())
        if url in seen:
            continue
        seen.add(url)
        cards.append(Card(url=url))
    return cards


def parse_detail(html: str, page_url: str) -> Listing | None:
    decoded_html = _replace_cfemails(html)
    job = None
    for obj in _load_jsonld_objects(decoded_html):
        t = obj.get("@type")
        types = t if isinstance(t, list) else [t]
        if any(str(x).lower() == "jobposting" for x in types if x):
            job = obj
            break

    title = ""
    company = ""
    company_url = ""
    location = ""
    description = ""
    posted_date = None
    deadline = None
    employment_type = ""
    url = page_url

    if job:
        title = str(job.get("title") or "").strip()
        desc = job.get("description")
        if isinstance(desc, str):
            description = html_to_text(desc)
        org = job.get("hiringOrganization")
        if isinstance(org, dict):
            company = str(org.get("name") or "").strip()
            same = org.get("sameAs")
            if isinstance(same, str):
                company_url = same.strip()
        loc = job.get("jobLocation")
        if isinstance(loc, dict):
            addr = loc.get("address")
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
        u = job.get("url")
        if isinstance(u, str) and u.strip():
            url = u.strip()

    if not title:
        m = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", decoded_html, re.I)
        if m:
            title = _clean(m.group(1))
    if not title:
        m = re.search(r'property="og:title"[^>]+content="([^"]+)"', decoded_html, re.I)
        if m:
            title = _clean(m.group(1))
    if not title:
        return None

    if not description:
        m = re.search(r'property="og:description"[^>]+content="([^"]+)"', decoded_html, re.I)
        if m:
            description = _clean(m.group(1))

    contact_email, contact_phone, _basvuru = extract_contacts(decoded_html, description)

    return Listing(
        title=title,
        company=company,
        location=location,
        url=url,
        apply_url=url,
        posted_date=str(posted_date) if posted_date else None,
        deadline=str(deadline)[:10] if deadline else None,
        employment_type=employment_type,
        description=description,
        contact_email=contact_email,
        contact_phone=contact_phone,
        company_url=company_url,
    )


class KampusumAdapter(SourceAdapter):
    id = "kampusum"

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        # Kampusum public listing page has no documented keyword/city query params.
        # We fetch the staj list and apply client-side keyword/location filtering.
        resp = self.http.get(LISTING_URL)
        cards = parse_list_cards(resp.text)
        self.log(f"kampusum: {len(cards)} raw card(s) parsed from listing page", "info")
        if not cards:
            self.log(
                "kampusum: no listing cards found - page structure changed, "
                "empty, or the response is not the staj list",
                "warning",
            )
            return []

        needles = [k.casefold() for k in keywords if k.strip()]
        candidates: list[Listing] = []
        skipped_location = 0
        for card in cards:
            try:
                detail_resp = self.http.get(card.url)
                listing = parse_detail(detail_resp.text, str(detail_resp.url))
            except SourceError as exc:
                self.log(f"detail fetch failed: {card.url} ({exc})", "warning")
                continue
            if listing is None:
                self.log(f"no parseable detail content: {card.url}", "warning")
                continue
            # City filter: a country-level or empty location cannot disprove the
            # configured cities, so it must not reject the listing.
            if locations and not is_country_level_location(listing.location):
                loc_hay = listing.location.casefold()
                if not any(city.casefold() in loc_hay for city in locations):
                    skipped_location += 1
                    continue
            candidates.append(listing)

        out = [
            item
            for item in candidates
            if keyword_hit(needles, f"{item.title} {item.description} {item.location}")
        ]
        if needles and candidates and not out:
            # /staj-ilanlari is a dedicated internship category page: every item
            # is already an internship, so a keyword miss must not hide them all.
            self.log(
                f"kampusum: keyword filter dropped all {len(candidates)} "
                "listing(s); keeping them (dedicated staj category page)",
                "warning",
            )
            out = candidates
        if skipped_location:
            self.log(
                f"kampusum: skipped {skipped_location} listing(s) outside the "
                f"configured cities ({', '.join(locations)})",
                "info",
            )

        self.log(
            f"kampusum: {len(out)} listing(s) kept "
            f"({len(candidates)} passed location, {len(cards)} raw card(s))",
            "info",
        )
        if not out:
            self.log(
                "kampusum: 0 listings after filtering - check the city list "
                "and keyword filters in config.yaml",
                "warning",
            )
        return out
