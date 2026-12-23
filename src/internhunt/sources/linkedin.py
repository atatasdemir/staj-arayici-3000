"""LinkedIn adapter (public, logged-out job pages only).

Site facts (verified during milestone 4):

- robots.txt disallows `/jobs-guest/`, `/jobs?runSearch*`, and
  `/jobs/view/externalApply/` (among others). Public job search/view pages are
  not explicitly allowed for scraping; guest endpoints are disallowed.
- LinkedIn User Agreement prohibits scraping/copying the Services via bots,
  crawlers, browser plugins/add-ons or similar technology, and prohibits
  bypassing access controls. This adapter therefore ships DISABLED by default
  in config.yaml and must be enabled knowingly.
- This adapter uses ONLY public logged-out pages (`/jobs/search`, `/jobs/view/...`)
  with a normal browser UA and polite delays. It NEVER logs in, never automates
  an account, and never bypasses CAPTCHAs/auth walls.
- Search queries are paced SEARCH_DELAY_SECONDS apart. The FIRST HTTP
  429/403/999 (never retried) or authwall/checkpoint on a search stops all
  further search queries and detail fetches for that run. Cards found before
  that are kept (card data only, `skip_expiry` set); with no cards at all the
  adapter raises a clear SourceError (recorded in scrape_sources/logs) and the
  "add listing by URL" fallback can be used.
- Pacing across runs (when the scrape engine passes ``db`` and ``settings``,
  config ``linkedin:``): a run sends at most ``max_searches_per_run``
  keyword/city searches, paced ``search_delay_seconds`` apart, those that have
  gone longest without a success first, shuffled among equals (history in
  ``source_state``). A failed search does not count as done, but goes to the
  back for one run. Only postings from the last ``posted_within_days`` are
  asked for; one search is one request whatever it returns, so this saves
  detail fetches, not searches. After a block, LinkedIn is
  not contacted at all for ``cooldown_hours``. Cards whose URL is already
  stored with a description get no detail fetch, so only new postings cost a
  ``/jobs/view/`` request. None of this works around a block: it only sends
  fewer requests.
- Detail pages: the FIRST HTTP 429/403/999 (never retried) or authwall/checkpoint
  on a `/jobs/view/` page stops all further detail fetches for that run, so the
  rate limit is not deepened. Remaining listings are built from the search card
  data alone.

Selectors/URL patterns (kept here, never guessed):
- Search: https://www.linkedin.com/jobs/search?keywords=...&location=...&position=1&pageNum=0&trk=public_jobs_jobs-search-bar_search-submit
- Cards: li > div.base-search-card[data-entity-urn]
  - link: a.base-card__full-link[href] (or any /jobs/view/ href)
  - title: h3.base-search-card__title
  - company: h4.base-search-card__subtitle a/text
  - location: span.job-search-card__location
  - date: time[datetime]
- Detail: /jobs/view/<slug>-<id>/ (public). Parsed from top-card-layout__title,
  topcard__org-name-link, topcard__flavor--bullet, posted-time-ago__text,
  show-more-less-html__markup (description), description__job-criteria-text
  (seniority/employment type/function/industries). JSON-LD/OG used as fallback.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

from internhunt.sources import base
from internhunt.sources.base import HttpStatusError, Listing, SourceAdapter, SourceError
from internhunt.sources.parsing import (
    clean_text,
    extract_contacts,
    find_job_posting,
    html_to_text,
    posting_company,
    posting_employment_type,
    posting_location,
)
from internhunt.text import fold

BASE_URL = "https://www.linkedin.com"
SEARCH_URL = f"{BASE_URL}/jobs/search"

# Jittered pause (min, max seconds) before every search query after the first.
# Search is what gets rate limited, so this is well above config delay_seconds.
SEARCH_DELAY_SECONDS: tuple[float, float] = (4.0, 8.0)
# Statuses that mean "stop asking": forbidden, rate limited, LinkedIn's bot block.
BLOCK_STATUSES: frozenset[int] = frozenset({403, 429, 999})


class LinkedInBlocked(SourceError):
    """LinkedIn answered with an authwall/checkpoint page instead of content."""


# Public logged-out search form params (observed on /jobs/search).
# f_E=1 = "Internship" experience level filter, so the public endpoint only
# returns internship postings (full-time roles are filtered server-side too;
# the title/location post-filters below are the safety net).
SEARCH_FIXED_PARAMS: list[tuple[str, str]] = [
    ("position", "1"),
    ("pageNum", "0"),
    ("trk", "public_jobs_jobs-search-bar_search-submit"),
    ("f_E", "1"),
]

# ----------------------------- selectors/patterns -----------------------------

_CARD_SPLIT_RE = re.compile(r'(?=<div[^>]*class="[^"]*\bbase-search-card\b)', re.I)
# job link (public view). Keep /jobs/view/ only.
_JOB_LINK_RE = re.compile(
    r'href="(https://[^"]*linkedin\.com/jobs/view/[^"?]+(?:\?[^"]*)?)"', re.I
)
_TITLE_RE = re.compile(
    r'<h3[^>]*class="[^"]*base-search-card__title[^"]*"[^>]*>(.*?)</h3>', re.S | re.I
)
_COMPANY_RE = re.compile(
    r'<h4[^>]*class="[^"]*base-search-card__subtitle[^"]*"[^>]*>(.*?)</h4>', re.S | re.I
)
_COMPANY_LINK_RE = re.compile(r"<a[^>]*>(.*?)</a>", re.S | re.I)
_LOCATION_RE = re.compile(
    r'<span[^>]*class="[^"]*job-search-card__location[^"]*"[^>]*>(.*?)</span>',
    re.S | re.I,
)
_DATE_RE = re.compile(r'<time[^>]*datetime="([^"]+)"[^>]*>', re.I)

# Detail page
_DETAIL_TITLE_RE = re.compile(
    r'<h2[^>]*class="[^"]*top-card-layout__title[^"]*"[^>]*>(.*?)</h2>', re.S | re.I
)
_DETAIL_COMPANY_RE = re.compile(
    r'<a[^>]*class="[^"]*topcard__org-name-link[^"]*"[^>]*>(.*?)</a>', re.S | re.I
)
_DETAIL_LOCATION_RE = re.compile(
    r'<span[^>]*class="[^"]*topcard__flavor--bullet[^"]*"[^>]*>(.*?)</span>',
    re.S | re.I,
)
_DETAIL_TIME_RE = re.compile(r'<time[^>]*datetime="([^"]+)"[^>]*>', re.I)
_DETAIL_DESC_RE = re.compile(
    r'<div[^>]*class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>',
    re.S | re.I,
)
_CRITERIA_ITEM_RE = re.compile(
    r'<li[^>]*class="[^"]*description__job-criteria-item[^"]*"[^>]*>(.*?)</li>',
    re.S | re.I,
)
_CRITERIA_HEADER_RE = re.compile(
    r'<h3[^>]*class="[^"]*description__job-criteria-subheader[^"]*"[^>]*>(.*?)</h3>',
    re.S | re.I,
)
_CRITERIA_VALUE_RE = re.compile(
    r'<span[^>]*class="[^"]*description__job-criteria-text[^"]*"[^>]*>(.*?)</span>',
    re.S | re.I,
)
_OG_TITLE_RE = re.compile(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', re.I)
_OG_DESC_RE = re.compile(r'<meta[^>]+property="og:description"[^>]+content="([^"]+)"', re.I)
_OG_URL_RE = re.compile(r'<meta[^>]+property="og:url"[^>]+content="([^"]+)"', re.I)
_CANONICAL_RE = re.compile(r'<link[^>]+rel="canonical"[^>]+href="([^"]+)"', re.I)


# Where LinkedIn redirects a logged-out visitor instead of serving the page.
WALL_PATHS = ("/authwall/", "/checkpoint/", "/uas/login/", "/login/")
# Markup that means we got what we asked for: a search result or a job description.
_JOB_CONTENT_MARKERS = ("base-search-card__title", "show-more-less-html__markup")
# Text that identifies a wall served in place of the page.
AUTHWALL_MARKERS = (
    "authwall",
    "sign in to continue",
    "join linkedin",
    "session_redirect",
    "/checkpoint/",
    "auth_wall_desktop",
    "authwall-login-form",
)


@dataclass(slots=True)
class Card:
    url: str
    title: str = ""
    company: str = ""
    location: str = ""
    posted_date: str | None = None
    employment_type: str = ""


def normalize_linkedin_job_url(url: str) -> str:
    """Canonicalize a public LinkedIn job URL (strip tracking query/fragment)."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = (parts.netloc or "").lower()
    if not netloc:
        return raw
    # Keep only the /jobs/view/<slug-id>/ path.
    path = parts.path or ""
    m = re.search(r"(/jobs/view/[^/?#]+)", path)
    if m:
        path = m.group(1)
    if path and not path.endswith("/"):
        path = path + "/"
    return urlunsplit((scheme, netloc, path, "", ""))


def is_linkedin_job_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.netloc or "").lower()
    return host.endswith("linkedin.com") and "/jobs/view/" in (parts.path or "")


def linkedin_job_id(url: str) -> str | None:
    m = re.search(r"-(\d{6,})(?:/|\?|$)", url or "")
    return m.group(1) if m else None


def is_authwall(html: str, final_url: str = "") -> bool:
    """Whether a response is a login/checkpoint wall instead of the requested page.

    It is one if we were redirected to a wall path, or if the body has wall text
    and no job content. Markers are never searched for in the URL, or in a page
    with job content (which links to job URLs): slugs contain company names.
    """
    path = urlsplit(final_url or "").path.lower().rstrip("/") + "/"
    if path.startswith(WALL_PATHS):
        return True
    body = html or ""
    if any(marker in body for marker in _JOB_CONTENT_MARKERS):
        return False
    body = body[:20000].lower()
    return any(marker in body for marker in AUTHWALL_MARKERS)


def parse_search_cards(html: str, final_url: str = "") -> list[Card]:
    """Parse public LinkedIn job search cards from a logged-out search page."""
    if is_authwall(html, final_url):
        raise LinkedInBlocked(
            "LinkedIn authwall/checkpoint page returned (login/CAPTCHA wall). "
            "No bypass is attempted; use add listing by URL later or try again."
        )
    chunks = _CARD_SPLIT_RE.split(html)
    cards: list[Card] = []
    seen: set[str] = set()
    for chunk in chunks:
        if "base-search-card" not in chunk:
            continue
        m_url = _JOB_LINK_RE.search(chunk)
        if not m_url:
            continue
        url = normalize_linkedin_job_url(m_url.group(1))
        if not url or url in seen:
            continue
        seen.add(url)

        m_title = _TITLE_RE.search(chunk)
        title = clean_text(m_title.group(1)) if m_title else ""
        if not title:
            # Some cards expose title in sr-only span; fallback.
            m_sr = re.search(r'<span class="sr-only">\s*(.*?)\s*</span>', chunk, re.S | re.I)
            title = clean_text(m_sr.group(1)) if m_sr else ""

        m_company = _COMPANY_RE.search(chunk)
        company = ""
        if m_company:
            m_a = _COMPANY_LINK_RE.search(m_company.group(1))
            company = clean_text((m_a.group(1) if m_a else m_company.group(1)))
        m_loc = _LOCATION_RE.search(chunk)
        location = clean_text(m_loc.group(1)) if m_loc else ""
        m_date = _DATE_RE.search(chunk)
        posted_date = m_date.group(1).strip() if m_date else None

        if not title:
            continue
        cards.append(
            Card(
                url=url,
                title=title,
                company=company,
                location=location,
                posted_date=posted_date,
            )
        )
    return cards


def _criteria_map(html: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in _CRITERIA_ITEM_RE.findall(html):
        h = _CRITERIA_HEADER_RE.search(item)
        v = _CRITERIA_VALUE_RE.search(item)
        if h and v:
            out[clean_text(h.group(1)).casefold()] = clean_text(v.group(1))
    return out


def parse_detail(html: str, page_url: str) -> Listing | None:
    """Parse a public LinkedIn job detail page into a Listing."""
    if is_authwall(html, page_url):
        raise LinkedInBlocked(
            "LinkedIn authwall/checkpoint page returned (login/CAPTCHA wall). "
            "No bypass is attempted; use add listing by URL later or try again."
        )

    title_m = _DETAIL_TITLE_RE.search(html)
    company_m = _DETAIL_COMPANY_RE.search(html)
    location_m = _DETAIL_LOCATION_RE.search(html)
    desc_m = _DETAIL_DESC_RE.search(html)

    title = clean_text(title_m.group(1)) if title_m else ""
    company = clean_text(company_m.group(1)) if company_m else ""
    location = clean_text(location_m.group(1)) if location_m else ""
    description = html_to_text(desc_m.group(1)) if desc_m else ""

    posted_date = None
    date_m = _DETAIL_TIME_RE.search(html)
    if date_m:
        posted_date = date_m.group(1).strip()

    criteria = _criteria_map(html)
    employment_type = criteria.get("employment type", "")

    # Fallbacks: OG/meta/JSON-LD when public page structure differs.
    if not title:
        og = _OG_TITLE_RE.search(html)
        if og:
            raw = clean_text(og.group(1))
            m = re.search(r"\bhiring\s+(.+?)\s+in\s+.+\s+\|\s+LinkedIn$", raw, re.I)
            title = m.group(1).strip() if m else raw.replace(" | LinkedIn", "").strip()
    if not description:
        ogd = _OG_DESC_RE.search(html)
        if ogd:
            description = clean_text(ogd.group(1))
    if not company:
        # Try JSON-LD JobPosting
        posting = find_job_posting(html, entity_encoded=True) or {}
        company, _ = posting_company(posting)
        title = title or str(posting.get("title") or "").strip()
        raw_description = posting.get("description")
        if not description and isinstance(raw_description, str):
            description = html_to_text(raw_description)
        location = location or posting_location(posting)
        posted_date = posted_date or posting.get("datePosted") or None
        employment_type = employment_type or posting_employment_type(posting)

    if not title:
        return None

    # Canonical URL
    canon = ""
    mcanon = _CANONICAL_RE.search(html)
    if mcanon:
        canon = normalize_linkedin_job_url(mcanon.group(1))
    if not canon:
        mog = _OG_URL_RE.search(html)
        if mog:
            canon = normalize_linkedin_job_url(mog.group(1))
    final_url = canon or normalize_linkedin_job_url(page_url)

    contact_email, contact_phone = extract_contacts(description)
    # Never invent contacts; only from actual description text.
    return Listing(
        title=title,
        company=company,
        location=location,
        url=final_url,
        apply_url=final_url,
        posted_date=posted_date,
        employment_type=employment_type,
        description=description,
        contact_email=contact_email,
        contact_phone=contact_phone,
    )


def _is_block(exc: SourceError) -> bool:
    """Whether LinkedIn is rate limiting or walling us. Trips both circuit breakers.

    Decided by status code or a detected wall, never by the error message, which
    contains the requested URL.
    """
    if isinstance(exc, HttpStatusError):
        return exc.status_code in BLOCK_STATUSES
    return isinstance(exc, LinkedInBlocked)


# ----------------------------- post-filters ---------------------------------
# The live DB showed two floods this section prevents: US/foreign listings
# (the public search is not country-scoped by default) and Turkish full-time
# roles that merely matched a keyword. Both filters run on the card data
# before any detail fetch and again on the merged listing afterwards.

_TURKEY_LABELS = {"tr", "turkiye", "turkey"}
# Turkish-market remote label; bare English "Remote" is not accepted as TR.
_REMOTE_TR_LABELS = {"uzaktan"}
# Foreign country names/aliases as they appear in LinkedIn locations (NFKD-
# folded). Any of these in a location rejects the listing outright.
_FOREIGN_COUNTRY_LABELS = {
    "birlesik devletler",
    "amerika birlesik devletleri",
    "united states",
    "united states of america",
    "usa",
    "amerika",
    "kanada",
    "canada",
    "almanya",
    "germany",
    "fransa",
    "france",
    "ingiltere",
    "united kingdom",
    "hollanda",
    "netherlands",
    "italya",
    "italy",
    "ispanya",
    "spain",
    "polonya",
    "poland",
    "romanya",
    "romania",
    "bulgaristan",
    "bulgaria",
    "azerbaycan",
    "azerbaijan",
    "guercistan",
    "georgia",
    "irak",
    "iran",
    "suriye",
    "rusya",
    "rusya federasyonu",
    "russia",
    "ukraina",
    "ukraine",
    "misir",
    "egypt",
    "birlesik arap emirlikleri",
    "united arab emirates",
    "katar",
    "qatar",
    "kuveyt",
    "kuwait",
    "suudi arabistan",
    "saudi arabia",
}

# Signals required in the TITLE of every kept listing.
TITLE_INTERNSHIP_SIGNALS: tuple[str, ...] = (
    "staj",
    "intern",
    "working student",
    "co-op",
    "aday mühendis",
    "yetenek programı",
)


def has_internship_signal(*texts: str) -> bool:
    """True when any text carries one of LinkedIn's internship signals."""
    return base.has_internship_signal(*texts, signals=TITLE_INTERNSHIP_SIGNALS)


def build_location_param(location: str) -> str:
    """Scope a configured location to the Turkish market: 'Kocaeli' -> 'Kocaeli, Türkiye'.

    Locations that already name Türkiye/Turkey/TR (or are a bare country
    value from config) are passed through unchanged.
    """
    raw = (location or "").strip()
    if not raw:
        return ""
    low = fold(raw)
    if "turkiye" in low or "turkey" in low or low == "tr":
        return raw
    return f"{raw}, Türkiye"


def location_ok(location: str, cities: list[str]) -> bool:
    """Keep only listings inside the configured cities (or country-level TR).

    - Empty location: nothing to judge -> keep.
    - Only Türkiye/TR/uzaktan parts ("Türkiye", "Uzaktan, Türkiye"):
      country-level -> keep.
    - Any part naming a foreign country ("Birleşik Devletler", "United
      States", "Almanya", ...) -> rejected outright, whatever the config.
    - Otherwise a specific place must match a configured city (NFKD-folded,
      so "Istanbul" matches "İstanbul"); with no cities configured there is
      nothing to enforce -> keep.
    """
    raw = (location or "").strip()
    if not raw:
        return True
    parts = [p for p in (fold(part) for part in raw.split(",")) if p]
    if parts and all(p in _TURKEY_LABELS or p in _REMOTE_TR_LABELS for p in parts):
        return True
    if any(p in _FOREIGN_COUNTRY_LABELS for p in parts):
        return False
    wanted = [c for c in cities if c and c.strip()]
    if not wanted:
        return True
    norm_loc = fold(raw)
    return any(fold(c) in norm_loc for c in wanted)


# source_state keys (table in db.py).
STATE_QUERY_HISTORY = "query_history"
STATE_BLOCKED_UNTIL = "blocked_until"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _query_key(pair: tuple[str, str]) -> str:
    return " | ".join(pair)


class LinkedInAdapter(SourceAdapter):
    id = "linkedin"

    def __init__(
        self,
        http,
        log=None,
        search_delay: tuple[float, float] | None = None,
        db=None,
        settings=None,
        now=_now,
        shuffle=random.shuffle,
    ) -> None:
        super().__init__(http, log=log)
        if search_delay is None:
            search_delay = (
                (settings.search_delay_min, settings.search_delay_max)
                if settings is not None
                else SEARCH_DELAY_SECONDS
            )
        self.search_delay = search_delay
        # Both optional: without them every query is sent each run (tests, import).
        self.db = db
        self.settings = settings
        self._now = now
        self._shuffle = shuffle
        # Query keys that worked / failed in this run.
        self._completed: list[str] = []
        self._failed: list[str] = []
        # Set once a search or detail fetch is blocked; then card-only for the run.
        self._details_blocked = False
        self._cooldown_started = False
        self._known_details = 0

    # ------------------------------------------------------------ run state

    def _state(self, key: str) -> str | None:
        return self.db.get_source_state(self.id, key) if self.db is not None else None

    def _set_state(self, key: str, value: str) -> None:
        if self.db is not None:
            self.db.set_source_state(self.id, key, value)

    def _cooldown_until(self) -> datetime | None:
        raw = self._state(STATE_BLOCKED_UNTIL)
        if not raw:
            return None
        try:
            until = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return until if until > self._now() else None

    def _start_cooldown(self) -> None:
        """Remember the block so the next runs leave LinkedIn alone (once per run)."""
        if self._cooldown_started:
            return
        self._cooldown_started = True
        if self.settings is None or self.settings.cooldown_hours <= 0:
            return
        until = self._now() + timedelta(hours=self.settings.cooldown_hours)
        self._set_state(STATE_BLOCKED_UNTIL, until.isoformat(timespec="seconds"))
        self.log(
            f"linkedin: rate limited - not contacting LinkedIn again until "
            f"{until.isoformat(timespec='minutes')} UTC ({self.settings.cooldown_hours:g} h cooldown)",
            "warning",
        )

    def _load_history(self) -> dict:
        """{"done": {query: when it last worked}, "failed": [queries the last run failed on]}."""
        try:
            history = json.loads(self._state(STATE_QUERY_HISTORY) or "{}")
            return {"done": dict(history.get("done", {})), "failed": list(history.get("failed", []))}
        except (ValueError, TypeError, AttributeError):
            return {"done": {}, "failed": []}

    def _save_history(self, all_pairs: list[tuple[str, str]]) -> None:
        """Remember what this run's searches did, for the next run's order."""
        done = self._load_history()["done"] | dict.fromkeys(
            self._completed, self._now().isoformat(timespec="seconds")
        )
        current = {_query_key(pair) for pair in all_pairs}
        history = {
            "done": {key: when for key, when in done.items() if key in current},
            "failed": self._failed,
        }
        self._set_state(STATE_QUERY_HISTORY, json.dumps(history, ensure_ascii=False))

    def _pick_queries(self, pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """This run's searches: the longest without a success first, ties shuffled.

        Searches the last run failed on go to the back for this one run, so a
        search that keeps getting blocked cannot hold up the others.
        """
        if self.db is None or self.settings is None:
            return pairs
        history = self._load_history()
        ordered = list(pairs)
        self._shuffle(ordered)
        # Stable sort: the shuffled order survives among equals. Never done = "".
        ordered.sort(
            key=lambda pair: (
                _query_key(pair) in history["failed"],
                history["done"].get(_query_key(pair), ""),
            )
        )
        return ordered[: self.settings.max_searches_per_run]

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not keywords:
            raise SourceError("no keywords configured (config: keywords)")

        cities = [c for c in (locations or []) if c and c.strip()]
        all_pairs = list(
            dict.fromkeys((keyword, city) for keyword in keywords for city in locations or [""])
        )
        self._completed = []
        self._failed = []
        self._details_blocked = False
        self._cooldown_started = False
        self.skip_expiry = False

        cooldown = self._cooldown_until()
        if cooldown is not None:
            # Asking again while still limited only extends the block.
            self.skip_expiry = True
            self.log(
                f"linkedin: skipped this run - still in the rate-limit cooldown until "
                f"{cooldown.isoformat(timespec='minutes')} UTC; existing LinkedIn listings "
                "are kept as they are. Use 'Add listing by URL' meanwhile.",
                "warning",
            )
            return []

        try:
            cards = self._search_cards(all_pairs)
        except SourceError:
            self._save_history(all_pairs)
            raise
        listings = self._to_listings(cards, cities)
        # Only now: if the process is killed while waiting between requests, the
        # cards are lost, so those searches must not count as done.
        self._save_history(all_pairs)
        return listings

    def _search_cards(self, all_pairs: list[tuple[str, str]]) -> dict[str, Card]:
        """Send this run's share of the keyword/city searches; cards keyed by URL.

        Sets `skip_expiry` when the result is partial. Raises SourceError when
        no search produced a card, unless a narrowed run simply found nothing.
        """
        cards: dict[str, Card] = {}
        failures: list[str] = []
        pairs = self._pick_queries(all_pairs)
        days = self.settings.posted_within_days if self.settings is not None else 0
        if len(pairs) < len(all_pairs):
            self.log(
                f"linkedin: sending {len(pairs)} of {len(all_pairs)} search queries this run "
                "(linkedin.max_searches_per_run), the longest-waiting ones first",
                "info",
            )
        for index, (keyword, location) in enumerate(pairs):
            params = list(SEARCH_FIXED_PARAMS) + [("keywords", keyword)]
            if location:
                # Scope the configured city to Türkiye so the public search
                # does not return US/foreign postings for the same keyword.
                params.append(("location", build_location_param(location)))
            if days:
                params.append(("f_TPR", f"r{days * 86400}"))
            try:
                response = self.http.get(
                    SEARCH_URL,
                    params=params,
                    delay=self.search_delay if index else None,
                    no_retry=BLOCK_STATUSES,
                )
                found = parse_search_cards(response.text, str(response.url))
            except SourceError as exc:
                # Surface as clear block/error for this source; don't hide.
                failures.append(f"{keyword}/{location or 'any'}: {exc}")
                self._failed.append(_query_key((keyword, location)))
                self.log(f"search blocked/failed for {keyword!r} {location!r}: {exc}", "warning")
                if _is_block(exc):
                    self._trip_search_breaker(
                        exc, unsent=len(pairs) - index - 1, kept=len(cards)
                    )
                    self._start_cooldown()
                    break
                continue
            self._completed.append(_query_key((keyword, location)))
            fresh = 0
            for card in found:
                if card.url not in cards:
                    cards[card.url] = card
                    fresh += 1
            self.log(
                f"query {keyword!r} location {location!r}: {len(found)} card(s), {fresh} new",
                "info",
            )

        # A query that failed or was never sent says nothing about whether the
        # listings only it would have found still exist. Neither does a date
        # filter: older postings are missing from the results but may be open.
        narrowed = len(pairs) < len(all_pairs) or days > 0
        self.skip_expiry = bool(failures) or narrowed

        if not cards:
            if failures:
                raise SourceError(
                    "LinkedIn search blocked or unavailable (public/logged-out). "
                    "No login/CAPTCHA bypass is attempted. "
                    "Try again later or use 'Add listing by URL'. "
                    f"First error: {failures[0]}"
                )
            if narrowed:
                # A few searches over recent postings can honestly find nothing.
                self.log(
                    "linkedin: this run's searches returned no postings"
                    + (f" from the last {days} days" if days else "")
                    + "; if every run says this, the page structure may have changed",
                    "warning",
                )
                return cards
            raise SourceError(
                "0 results for every keyword/location - page structure changed, "
                "blocked, or keywords/locations are too narrow"
            )

        return cards

    def _to_listings(self, cards: dict[str, Card], cities: list[str]) -> list[Listing]:
        """Filter the cards and add detail page data to the ones that stay."""
        # Strict post-filters (also applied before each detail fetch so
        # irrelevant /jobs/view/ requests are never made):
        # - title must carry an internship signal (drops full-time roles),
        # - location must be inside the configured cities / Türkiye
        #   (drops US and other foreign listings).
        listings: list[Listing] = []
        dropped_title = 0
        dropped_location = 0
        self._known_details = 0
        for card in cards.values():
            if not has_internship_signal(card.title):
                dropped_title += 1
                continue
            if not location_ok(card.location, cities):
                dropped_location += 1
                continue
            listing = self._detail_or_card(card)
            if not has_internship_signal(listing.title):
                dropped_title += 1
                continue
            if not location_ok(listing.location, cities):
                dropped_location += 1
                continue
            listings.append(listing)

        if self._known_details:
            self.log(
                f"linkedin: {self._known_details} card(s) already stored with a description; "
                "no detail page fetched for them",
                "info",
            )
        if dropped_title:
            self.log(
                f"linkedin: dropped {dropped_title} card(s) without an "
                "internship signal in the title (full-time roles)",
                "info",
            )
        if dropped_location:
            self.log(
                f"linkedin: dropped {dropped_location} card(s) outside the "
                f"configured cities/Türkiye ({', '.join(cities) or 'none configured'})",
                "info",
            )
        if cards and not listings:
            self.log(
                "linkedin: 0 listings after filtering - every parsed card was "
                "a non-internship title or a foreign/out-of-city location",
                "warning",
            )
        elif listings:
            self.log(
                f"linkedin: {len(listings)} listing(s) kept of {len(cards)} parsed card(s)",
                "info",
            )
        return listings

    def _trip_search_breaker(self, exc: SourceError, *, unsent: int, kept: int) -> None:
        """Stop talking to LinkedIn for the rest of the run, detail pages included."""
        self._details_blocked = True
        message = (
            f"search circuit breaker tripped ({exc}); "
            f"not sending the remaining {unsent} search query(s) this run"
        )
        if kept:
            message += (
                f". Keeping the {kept} card(s) already found, without detail pages; "
                "existing LinkedIn listings will not be expired"
            )
        self.log(message, "warning")

    def _stop_details(self, exc: SourceError) -> None:
        """Remember a 429/authwall so the rest of the run uses card data only."""
        self._details_blocked = True
        self.log(
            "detail fetching stopped for the rest of this run "
            f"(rate limit / authwall: {exc}); remaining cards stored as card data only",
            "warning",
        )

    def _detail_or_card(self, card: Card) -> Listing:
        if self._details_blocked:
            # Already walled once this run - do not hammer /jobs/view/ again.
            return self._listing_from_card(card)
        if self.db is not None and self.db.has_description_for_url(card.url):
            # Known posting: the stored description is kept by the upsert
            # (empty incoming fields never blank out known data).
            self._known_details += 1
            return self._listing_from_card(card)
        try:
            response = self.http.get(card.url, no_retry=BLOCK_STATUSES)
        except SourceError as exc:
            return self._card_after_detail_error(card, exc, "detail fetch failed")
        try:
            detail = parse_detail(response.text, str(response.url))
        except SourceError as exc:
            return self._card_after_detail_error(card, exc, "detail blocked")
        if detail is None:
            self.log(f"no parseable detail content, storing card data only: {card.url}", "warning")
            return self._listing_from_card(card)
        # The card fills whatever the detail page did not show.
        for name in ("url", "location", "posted_date", "title", "company"):
            if not getattr(detail, name):
                setattr(detail, name, getattr(card, name))
        return detail

    def _card_after_detail_error(self, card: Card, exc: SourceError, problem: str) -> Listing:
        """Fall back to card data; a block also ends detail fetching and starts the cooldown."""
        self.log(f"{problem}, storing card data only: {card.url} ({exc})", "warning")
        if _is_block(exc):
            self._stop_details(exc)
            self._start_cooldown()
        return self._listing_from_card(card)

    @staticmethod
    def _listing_from_card(card: Card) -> Listing:
        return Listing(
            title=card.title,
            company=card.company,
            location=card.location,
            url=card.url,
            apply_url=card.url,
            posted_date=card.posted_date,
            employment_type=card.employment_type,
        )
