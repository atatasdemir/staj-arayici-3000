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

import re
from dataclasses import dataclass
from functools import partial
from html import unescape
from urllib.parse import urljoin

from internhunt.sources.base import Listing, SourceAdapter, SourceError
from internhunt.sources.parsing import (
    clean_text,
    find_job_posting,
    html_to_text,
    is_country_level_location,
    jsonld_objects,
    posting_company,
    posting_employment_type,
    parse_tr_date,
    posting_location,
)
from internhunt.text import fold

BASE_URL = "https://kampusum.co"
LISTING_URL = f"{BASE_URL}/staj-ilanlari"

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

# Words on either side of a tag stay separate words.
_clean = partial(clean_text, tag_as=" ")


@dataclass(slots=True)
class Card:
    url: str
    title: str = ""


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


def parse_list_cards(html: str) -> list[Card]:
    cards: list[Card] = []
    seen: set[str] = set()
    for obj in jsonld_objects(html):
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
    job = find_job_posting(decoded_html) or {}

    title = str(job.get("title") or "").strip()
    company, company_url = posting_company(job)
    raw_description = job.get("description")
    description = html_to_text(raw_description) if isinstance(raw_description, str) else ""
    posted_date = job.get("datePosted")
    deadline = job.get("validThrough")
    job_url = job.get("url")
    url = (job_url.strip() if isinstance(job_url, str) else "") or page_url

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

    # The posting's own text is right where the two differ: validThrough looks
    # generated (it was exactly 30 days after datePosted).
    m = _CLOSING_DATE_RE.search(description)
    deadline = (parse_tr_date(m.group(1)) if m else None) or deadline

    contact_email, contact_phone, _basvuru = extract_contacts(decoded_html, description)

    return Listing(
        title=title,
        company=company,
        location=posting_location(job),
        url=url,
        apply_url=url,
        posted_date=str(posted_date) if posted_date else None,
        deadline=str(deadline)[:10] if deadline else None,
        employment_type=posting_employment_type(job),
        description=description,
        contact_email=contact_email,
        contact_phone=contact_phone,
        company_url=company_url,
    )


# "İlan Bitiş Tarihi: 10.12.2026"
_CLOSING_DATE_RE = re.compile(r"İlan Bitiş Tarihi\s*:\s*(\d[^\n]*)")

# "<span id="total-count">1</span> ilan bulundu"
_TOTAL_COUNT_RE = re.compile(r'id="total-count"[^>]*>\s*(\d+)')


class KampusumAdapter(SourceAdapter):
    id = "kampusum"

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        # Kampusum public listing page has no documented keyword/city query params.
        # Every item on the staj list is an internship: only the city is checked
        # here, and the relevance score judges the rest.
        _ = keywords
        self.skip_expiry = False
        resp = self.http.get(LISTING_URL)
        cards = parse_list_cards(resp.text)
        self.log(f"kampusum: {len(cards)} raw card(s) parsed from listing page", "info")
        if not cards:
            total = _TOTAL_COUNT_RE.search(resp.text)
            if total and int(total.group(1)) == 0:
                self.log("kampusum: the site lists no internships right now", "info")
                return []
            self.skip_expiry = True
            count = f"the page says {total.group(1)} listing(s)" if total else "no listing count either"
            self.report_problem(f"kampusum: no listing cards could be read ({count})")
            return []

        out: list[Listing] = []
        skipped_location = 0
        for card in cards:
            try:
                detail_resp = self.http.get(card.url)
                listing = parse_detail(detail_resp.text, str(detail_resp.url))
            except SourceError as exc:
                self.skip_expiry = True
                self.log(f"detail fetch failed: {card.url} ({exc})", "warning")
                continue
            if listing is None:
                self.skip_expiry = True
                self.log(f"no parseable detail content: {card.url}", "warning")
                continue
            # City filter: a country-level or empty location cannot disprove the
            # configured cities, so it must not reject the listing.
            if locations and not is_country_level_location(listing.location):
                loc_hay = fold(listing.location)
                if not any(fold(city) in loc_hay for city in locations):
                    skipped_location += 1
                    continue
            out.append(listing)

        if skipped_location:
            self.log(
                f"kampusum: skipped {skipped_location} listing(s) outside the "
                f"configured cities ({', '.join(locations)})",
                "info",
            )

        self.log(
            f"kampusum: {len(out)} listing(s) kept of {len(cards)} raw card(s)",
            "info",
        )
        if not out:
            self.log(
                "kampusum: 0 listings after filtering - check the city list "
                "in config.yaml",
                "warning",
            )
        return out
