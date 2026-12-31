"""Youthside / talentpickup.co adapter (https://talentpickup.co).

Site facts (verified live during milestone 6 and again against the current
markup):

- robots.txt: not found (404); the site uses meta robots tags with
  index/follow, and no robots.txt was returned, so we assume allowance
  for good-faith crawling of public job listing pages.
- Terms of Service / User Agreement: checked live; no explicit scraping
  prohibition found, but the site is a private platform — adapter ships
  DISABLED by default and must be enabled knowingly (see NOTES.md here).
- Listing pages are server-rendered HTML at
  /<slug>/ilanlar (e.g. /anadolu-isuzu/ilanlar). **Not** JavaScript-rendered:
  the job cards are present in the initial HTML response, so no headless
  browser is required (Playwright stays out of the web server process).
- Each company has its own slugged page; no global search across all
  companies — the adapter iterates over configured `youthside_slugs`.

Card markup (observed live, redesigned since milestone 6 — the old
`<article class="job-card">` grid is gone):

    <a href="https://talentpickup.co/<slug>/ilanlar/<job-slug>" class="...group">
      <img alt="<title>" ...>
      <div class="flex-1 ...">
        <h3>...title...</h3>
        <div class="flex items-center gap-2 mb-3">
          <span class="bg-primary-50 ...">Staj</span>      <- employment type
        </div>
        <p class="text-sm text-gray-500 ...">...snippet...</p>
        <div class="flex flex-wrap gap-2 mb-4">
          <span ...><span ...>location_on</span> Kocaeli </span>
          <span ...><span ...>work</span> Ofis </span>
          <span ...><span ...>calendar_clock</span> 30 Aralık 2026 </span>
        </div>
        <span ...>İlanı İncele ...</span>
      </div>
    </a>

Detail pages carry a `job-description` div with the full HTML text and a
"Detaylar" list (İlan Türü / Yayınlanma Tarihi / Son Başvuru / Çalışma
Lokasyonları). There is **no** JobPosting JSON-LD on detail pages (only
Organization + BreadcrumbList + WebPage), so HTML parsing is the primary
path and JSON-LD is kept as a bonus when a page does expose it.

- The "Hemen Başvur" button points at a `giris-yap/?redirect_url=...` login
  redirect. That is never followed or bypassed; `apply_url` is the detail page
  itself, which is where the button lives.
- Contact info (email/phone) is not exposed — extraction runs only over the
  description text and returns empty strings when nothing is found.

Filtering policy for single-company pages: a configured keyword list such as
"makine mühendisliği stajı" is far narrower than what one company actually
posts, so keywords are logged but never used to drop cards — every card on the
page is kept. The city filter stays, but a card whose location is empty or only
country-level cannot disprove the configured cities and is kept too.

Fixture files (fetched once from talentpickup.co, polite with delays) are
committed under tests/fixtures/ so selector breakage is caught offline:
tests/fixtures/youthside_*.html
"""

from __future__ import annotations

import re
from functools import partial
from urllib.parse import urljoin

from internhunt.sources.base import HttpClient, Listing, SourceAdapter, SourceError
from internhunt.sources.parsing import (
    clean_text,
    extract_contacts,
    find_job_posting,
    html_to_text,
    is_country_level_location,
    jsonld_objects,
    parse_tr_date,
    posting_company,
    posting_employment_type,
    posting_location,
)
from internhunt.text import fold as _norm

BASE_URL = "https://talentpickup.co"
# Each configured slug gets its own page: /<slug>/ilanlar
COMPANY_PAGE_URL = f"{BASE_URL}/{{slug}}/ilanlar"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ANCHOR_RE = re.compile(r'<a\s[^>]*?href="([^"]+)"[^>]*>', re.I)

# Words on either side of a tag stay separate words.
_clean_text = partial(clean_text, tag_as=" ")


def _balanced_block(html: str, start: int, tag: str) -> str:
    """Return the element that begins at `start`, depth-counted for `tag`."""
    pattern = re.compile(rf"<{tag}\b|</{tag}\s*>", re.I)
    depth = 0
    pos = start
    while True:
        m = pattern.search(html, pos)
        if not m:
            return html[start:]
        if m.group(0).startswith("</"):
            depth -= 1
            if depth <= 0:
                return html[start : m.end()]
        else:
            depth += 1
        pos = m.end()


def _is_job_url(url: str) -> bool:
    """True for /<slug>/ilanlar/<job-slug>; False for the bare list URL."""
    return bool(re.search(r"/ilanlar/[^/?#]+", url or ""))


def _icon_value(block: str, icon: str) -> str:
    """Text next to a Material icon, e.g. `location_on` -> 'Kocaeli'."""
    m = re.search(
        rf"<span[^>]*>\s*<span[^>]*>\s*{re.escape(icon)}\s*</span>\s*([\s\S]*?)</span>",
        block,
        re.I,
    )
    return _clean_text(m.group(1)) if m else ""


def _panel_value(html: str, label: str) -> str:
    """Value under a 'Detaylar' label such as 'Son Başvuru'."""
    m = re.search(
        rf"<p[^>]*>\s*{re.escape(label)}\s*</p>\s*<p[^>]*>([\s\S]*?)</p>",
        html,
        re.I,
    )
    return _clean_text(m.group(1)) if m else ""


def page_company(html: str) -> str:
    """Company name from the page's JSON-LD Organization (present on list+detail)."""
    for obj in jsonld_objects(html):
        if obj.get("@type") == "Organization":
            name = obj.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()
    return ""


# ---------------------------------------------------------------------------
# Search page parsing
# ---------------------------------------------------------------------------


def parse_search_cards(html: str, company: str = "") -> list[dict]:
    """Extract job cards from a talentpickup company page.

    Returns dicts with keys: title, company, location, url, posted_date,
    deadline, employment_type, description. `company` is the page-level
    fallback (JSON-LD Organization) when a card carries none.
    """
    if not html:
        return []
    cards: list[dict] = []
    seen: set[str] = set()
    company = company or page_company(html)

    for m in _ANCHOR_RE.finditer(html):
        url = urljoin(BASE_URL + "/", (m.group(1) or "").strip())
        if not _is_job_url(url) or url in seen:
            continue

        block = _balanced_block(html, m.start(), "a")

        title_m = re.search(r"<h[23][^>]*>([\s\S]*?)</h[23]>", block, re.I)
        title = _clean_text(title_m.group(1)) if title_m else ""
        if not title:
            continue  # nav/tab links also live under /.../ilanlar

        # Employment type badge, e.g. <span class="bg-primary-50 ...">Staj</span>
        emp_m = re.search(
            r'<span[^>]*class="[^"]*\bbg-primary-50\b[^"]*"[^>]*>([\s\S]*?)</span>',
            block,
            re.I,
        )
        employment_type = _clean_text(emp_m.group(1)) if emp_m else ""

        # Snippet: prefer the grey body paragraph, fall back to any <p>.
        desc_m = re.search(
            r'<p[^>]*class="[^"]*\btext-gray-500\b[^"]*"[^>]*>([\s\S]*?)</p>',
            block,
            re.I,
        )
        if not desc_m:
            desc_m = re.search(r"<p[^>]*>([\s\S]*?)</p>", block, re.I)
        description = _clean_text(desc_m.group(1)) if desc_m else ""

        location = _icon_value(block, "location_on")
        deadline_raw = _icon_value(block, "calendar_clock")

        seen.add(url)
        cards.append(
            {
                "title": title,
                "company": company,
                "location": location,
                "url": url,
                "posted_date": "",
                "deadline": parse_tr_date(deadline_raw) or "",
                "employment_type": employment_type,
                "description": description,
            }
        )
    return cards


# ---------------------------------------------------------------------------
# Detail page parsing
# ---------------------------------------------------------------------------


def parse_detail(html: str, page_url: str) -> dict | None:
    """Parse a job detail page; returns None only when no title can be found.

    JSON-LD JobPosting wins when present (bonus), otherwise the HTML structure
    above is used: h1/og:title, the `job-description` div and the Detaylar list.
    """
    if not html:
        return None

    # 1) JSON-LD JobPosting (not currently emitted by the site, kept as a bonus).
    posting = find_job_posting(html) or {}
    title = str(posting.get("title") or "").strip()
    company, company_url = posting_company(posting)
    company = company or page_company(html)
    raw_description = posting.get("description")
    description = (
        html_to_text(raw_description, split_cells=True)
        if isinstance(raw_description, str)
        else ""
    )
    posted_date = str(posting.get("datePosted") or "")
    deadline = str(posting.get("validThrough") or "")[:10]
    employment_type = posting_employment_type(posting)
    location = posting_location(posting, ("addressLocality", "addressRegion"))

    # 2) HTML fallbacks.
    if not title:
        m = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", html, re.I)
        if m:
            title = _clean_text(m.group(1))
    if not title:
        m = re.search(r'property="og:title"[^>]*content="([^"]*)"', html, re.I)
        if m:
            # "Title 🚀 | Anadolu Isuzu | Youthside" -> "Title 🚀"
            title = _clean_text(m.group(1)).split("|")[0].strip()

    if not description:
        m = re.search(
            r'<div[^>]*class="[^"]*\bjob-description\b[^"]*"[^>]*>', html, re.I
        )
        if m:
            description = html_to_text(
                _balanced_block(html, m.start(), "div"), split_cells=True
            )
    if not description:
        m = re.search(r'name="description"[^>]*content="([^"]*)"', html, re.I)
        if m:
            description = _clean_text(m.group(1))

    # Detaylar list.
    employment_type = employment_type or _panel_value(html, "\u0130lan T\u00fcr\u00fc")
    posted_date = posted_date or parse_tr_date(_panel_value(html, "Yay\u0131nlanma Tarihi")) or ""
    deadline = deadline or parse_tr_date(_panel_value(html, "Son Ba\u015fvuru")) or ""
    location = location or _panel_value(html, "Çal\u0131\u015fma Lokasyonlar\u0131")

    if not title:
        return None

    contact_email, contact_phone = extract_contacts(description)

    return {
        "title": title,
        "company": company,
        "description": description,
        "posted_date": posted_date,
        "deadline": deadline,
        "employment_type": employment_type,
        # Never follow/bypass the login-gated "Hemen Başvur" redirect; point at the
        # detail page that hosts the button instead.
        "apply_url": page_url,
        "company_url": company_url,
        "contact_email": contact_email,
        "contact_phone": contact_phone,
        "location": location,
    }


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class YouthsideAdapter(SourceAdapter):
    id = "youthside"

    def __init__(
        self,
        http: HttpClient,
        log=None,
        slugs: list[str] | None = None,
    ) -> None:
        super().__init__(http, log=log)
        self.slugs = slugs or []

    # -- search ------------------------------------------------------------

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not self.slugs:
            raise SourceError(
                "no youthside slugs configured (config: youthside_slugs)"
            )

        needles = [k.casefold() for k in (keywords or []) if k.strip()]
        results: list[Listing] = []
        seen_keys: set[str] = set()
        raw_total = 0
        keyword_hits = 0
        skipped_location = 0

        self.skip_expiry = False
        empty_pages = 0
        for slug in self.slugs:
            page_url = COMPANY_PAGE_URL.format(slug=slug)
            try:
                html = self.http.get(page_url).text
            except SourceError as exc:
                self.skip_expiry = True
                self.log(f"failed to fetch {page_url}: {exc}", "warning")
                continue

            company = page_company(html)
            cards = parse_search_cards(html, company=company)
            raw_total += len(cards)
            # Always report the raw count BEFORE any filtering so a redesign
            # (0 cards) is distinguishable from "everything was filtered out".
            self.log(
                f"youthside/{slug}: {len(cards)} raw card(s) found before filtering",
                "info",
            )
            if not cards and company:
                # The company's own page, without openings. A redesign could look
                # the same, so nothing is expired on this evidence.
                self.skip_expiry = True
                empty_pages += 1
                self.log(f"youthside/{slug}: {company} lists no open positions", "info")
                continue
            if not cards:
                self.log(
                    f"youthside/{slug}: no job cards parsed - page structure "
                    "changed, the slug is wrong, or the response is blocked "
                    "(the list itself is server-rendered, not JS-only)",
                    "warning",
                )
                continue

            for card in cards:
                key = "|".join(
                    part
                    for part in (
                        _norm(card.get("title", "")),
                        _norm(card.get("company", "")),
                        _norm(card.get("location", "")),
                    )
                    if part
                )
                if key in seen_keys:
                    continue
                seen_keys.add(key)

                if needles and keyword_hit_text(needles, card):
                    keyword_hits += 1

                # City filter. A card without (or with only country-level)
                # location cannot disprove the configured cities, so keep it.
                card_location = card.get("location", "")
                if locations and not is_country_level_location(card_location):
                    if not any(
                        _norm(city) in _norm(card_location) for city in locations
                    ):
                        skipped_location += 1
                        continue

                listing = self._to_listing(card, slug)
                if listing:
                    results.append(listing)

        if raw_total == 0 and empty_pages:
            return []
        if raw_total == 0:
            raise SourceError(
                "0 job cards parsed from every youthside page - the page "
                "structure changed, the slug is wrong, or the response was blocked"
            )

        if skipped_location:
            self.log(
                f"youthside: skipped {skipped_location} card(s) outside the "
                f"configured cities ({', '.join(locations)})",
                "info",
            )
        if needles:
            self.log(
                f"youthside: {keyword_hits}/{raw_total} raw card(s) match the "
                "configured keywords; all cards are kept anyway (single-company "
                "pages are already filtered by the configured slugs)",
                "info",
            )
        if not results:
            self.log(
                "youthside: 0 listings after filtering - check cities in "
                "config.yaml (duplicate cards are also dropped)",
                "warning",
            )
        self.log(f"youthside: {len(results)} listing(s) kept of {raw_total} raw card(s)", "info")
        return results

    # -- detail ------------------------------------------------------------

    def _to_listing(self, card: dict, slug: str) -> Listing | None:
        """Enrich a card with its detail page; fall back to card data only."""
        detail: dict | None = None
        url = card.get("url", "")
        if url:
            try:
                resp = self.http.get(url)
                detail = parse_detail(resp.text, str(resp.url))
            except SourceError as exc:
                self.log(
                    f"detail fetch failed, using card data: {url} ({exc})", "warning"
                )
        if detail is None:
            self.log(f"no parseable detail content, using card data: {url}", "warning")
            detail = {}

        def pick(key: str) -> str:
            return str(detail.get(key) or "") or str(card.get(key) or "")

        title = pick("title")
        if not title:
            return None
        return Listing(
            title=title,
            company=pick("company"),
            location=pick("location"),
            url=card.get("url", ""),
            apply_url=str(detail.get("apply_url") or card.get("url", "")),
            posted_date=pick("posted_date") or None,
            deadline=pick("deadline") or None,
            employment_type=pick("employment_type"),
            description=pick("description"),
            contact_email=str(detail.get("contact_email") or ""),
            contact_phone=str(detail.get("contact_phone") or ""),
            company_url=str(detail.get("company_url") or ""),
        )


# ---------------------------------------------------------------------------
# Filtering helpers (kept module-local: single-company pages behave differently
# from the global search sources)
# ---------------------------------------------------------------------------


def keyword_hit_text(needles: list[str], card: dict) -> bool:
    """Whether a card matches at least one configured keyword (informational)."""
    if not needles:
        return False
    hay = " ".join(
        str(card.get(k, "") or "") for k in ("title", "description", "employment_type")
    ).casefold()
    return any(needle in hay for needle in needles)


# ---------------------------------------------------------------------------
# Module exports
# ---------------------------------------------------------------------------

__all__ = [
    "YouthsideAdapter",
    "parse_search_cards",
    "parse_detail",
    "page_company",
    "parse_tr_date",
    "is_country_level_location",
    "COMPANY_PAGE_URL",
    "_norm",
    "_clean_text",
]
