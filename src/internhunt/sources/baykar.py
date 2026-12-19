"""Baykar career site (https://kariyer.baykartech.com) - internship programs.

Site facts (verified live in a browser, Dec 2026):

- robots.txt allows everything except account pages and ``/<lang>/career/*``;
  the JSON endpoints below and the detail pages are not disallowed. No terms
  of use were found, so the adapter ships DISABLED by default
  (``DEFAULT_SOURCES``) like the other unverifiable sources; enable knowingly.
- The "Açık Pozisyonlar" page is filled from JSON (Django REST Framework):
  - ``/tr/basvuru/serializerProgramTypeSerializerListViewSet/`` lists the
    application types, e.g. ``{"id": 1, "text": "İş"}`` and
    ``{"id": 305, "text": "2027 Yaz Dönemi Staj"}``. The internship type id
    changes every season, so it is looked up by name ("staj"), never hardcoded.
  - ``/tr/basvuru/serializerProgram/?page=N&search=&program_category_ids=&type=<id>``
    returns ``{count, next, previous, results}``, 12 programs a page; follow
    ``next``. Each result has ``text`` (title), ``category.text`` (unit),
    ``new_slug``, ``active``/``visible``/``stop_application``, ``title_text``
    ("Mühendis", "Teknisyen / Tekniker / Lisansiyer").
- Detail page: ``/tr/acik-pozisyonlar/detay/<new_slug>``, server-rendered;
  ``div.internContentLeft`` holds the ``h4`` title and the description. The
  "Başvur" button needs a login: never followed; ``apply_url`` = detail page.
- The season deadline is on ``/tr/staj/``: a ``div.internContentLeft`` per
  season (``h4`` = the type name) with a ``Son Başvuru Tarihi`` timeline item.
- 141 programs were open for summer 2027. To stay polite, detail pages are
  only fetched for programs not yet stored with a description (needs ``db``);
  the rest are refreshed from the list data.
"""

from __future__ import annotations

import re
import unicodedata

from bs4 import BeautifulSoup

from internhunt.sources.base import HttpClient, Listing, SourceAdapter, SourceError
from internhunt.sources.youthside import parse_tr_date

BASE_URL = "https://kariyer.baykartech.com"
TYPES_URL = f"{BASE_URL}/tr/basvuru/serializerProgramTypeSerializerListViewSet/"
PROGRAMS_URL = f"{BASE_URL}/tr/basvuru/serializerProgram/"
STAJ_PAGE_URL = f"{BASE_URL}/tr/staj/"
DETAIL_URL = f"{BASE_URL}/tr/acik-pozisyonlar/detay/{{slug}}"
COMPANY = "Baykar"
MAX_PAGES = 30  # 12 programs a page; 141 programs = 12 pages in Dec 2026

_WS_RE = re.compile(r"\s+")


def _fold(value: str) -> str:
    value = (value or "").replace("\u0130", "I").replace("\u0131", "i")
    folded = unicodedata.normalize("NFKD", value)
    return "".join(c for c in folded if not unicodedata.combining(c)).casefold()


def _text(node) -> str:
    return _WS_RE.sub(" ", node.get_text(" ", strip=True)).strip() if node else ""


def internship_types(data: dict) -> list[dict]:
    """Types whose name says staj/intern (e.g. "2027 Yaz Dönemi Staj")."""
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise SourceError("baykar: unexpected program type response (no 'results')")
    return [
        t for t in results
        if isinstance(t, dict) and re.search(r"\b(staj|intern)", _fold(str(t.get("text", ""))))
    ]


def open_programs(data: dict) -> list[dict]:
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list):
        raise SourceError("baykar: unexpected program list response (no 'results')")
    return [
        p for p in results
        if isinstance(p, dict)
        and p.get("active", True)
        and p.get("visible", True)
        and not p.get("stop_application", False)
        and p.get("new_slug")
    ]


def season_deadlines(html: str) -> dict[str, str]:
    """{folded season name: ISO deadline} from the /tr/staj/ page."""
    soup = BeautifulSoup(html, "html.parser")
    deadlines: dict[str, str] = {}
    for block in soup.select("div.internContentLeft"):
        name = _text(block.find("h4"))
        for item in block.select("li"):
            if "son basvuru" in _fold(_text(item.find("h5"))):
                date = parse_tr_date(_text(item.find("p")))
                if name and date:
                    deadlines[_fold(name)] = date
                break
    return deadlines


def parse_detail(html: str) -> str:
    """Plain-text description of a detail page ('' when not found)."""
    soup = BeautifulSoup(html, "html.parser")
    box = soup.select_one("div.internContentLeft")
    if box is None:
        return ""
    for tag in box.select("h4, section, button, img, .tagContent"):
        tag.decompose()
    lines: list[str] = []
    for item in box.find_all(["p", "li"]):
        line = _text(item)
        if line:
            lines.append(("- " if item.name == "li" else "") + line)
    return "\n".join(lines)


class BaykarAdapter(SourceAdapter):
    id = "baykar"

    def __init__(self, http: HttpClient, log=None, db=None) -> None:
        super().__init__(http, log=log)
        self.db = db  # optional: skip detail pages already stored

    def _json(self, url: str, params=None) -> dict:
        response = self.http.get(url, params=params)
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError(f"baykar: {url} did not return JSON - endpoint changed?") from exc

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        self.skip_expiry = False
        types = internship_types(self._json(TYPES_URL))
        if not types:
            # A real state between seasons: nothing to apply for right now.
            self.skip_expiry = True
            self.log("baykar: no internship application type is open right now", "info")
            return []

        deadlines: dict[str, str] = {}
        try:
            deadlines = season_deadlines(self.http.get(STAJ_PAGE_URL).text)
        except SourceError as exc:
            self.log(f"baykar: could not read season deadlines ({exc})", "warning")

        listings: list[Listing] = []
        fetched_details = 0
        for kind in types:
            programs, complete = self._programs(kind)
            if not complete:
                self.skip_expiry = True
            deadline = deadlines.get(_fold(str(kind.get("text", ""))))
            self.log(
                f"baykar: {len(programs)} open program(s) in '{kind.get('text')}'"
                + (f", deadline {deadline}" if deadline else ""),
                "info",
            )
            for program in programs:
                listing, fetched = self._to_listing(program, kind, deadline)
                fetched_details += fetched
                listings.append(listing)
        self.log(
            f"baykar: {len(listings)} listing(s), {fetched_details} detail page(s) fetched "
            "(known programs reuse the stored description)",
            "info",
        )
        return listings

    def _programs(self, kind: dict) -> tuple[list[dict], bool]:
        programs: list[dict] = []
        url: str | None = PROGRAMS_URL
        params = [("page", "1"), ("search", ""), ("program_category_ids", ""), ("type", str(kind["id"]))]
        pages = 0
        while url and pages < MAX_PAGES:
            try:
                data = self._json(url, params=params)
            except SourceError as exc:
                if pages == 0:
                    raise
                self.log(f"baykar: program page {pages + 1} failed, keeping earlier pages ({exc})", "warning")
                return programs, False
            programs.extend(open_programs(data))
            pages += 1
            url, params = data.get("next"), None  # `next` already carries the query
        return programs, True

    def _to_listing(self, program: dict, kind: dict, deadline: str | None) -> tuple[Listing, int]:
        url = DETAIL_URL.format(slug=program["new_slug"])
        description = ""
        fetched = 0
        if self.db is None or not self.db.has_description_for_url(url):
            try:
                description = parse_detail(self.http.get(url).text)
                fetched = 1
            except SourceError as exc:
                self.log(f"baykar: detail failed, storing list data only: {url} ({exc})", "warning")
        employment = str(kind.get("text", "Staj"))
        if program.get("title_text"):
            employment += f" ({program['title_text']})"
        return (
            Listing(
                title=str(program.get("text", "")).strip(),
                company=COMPANY,
                url=url,
                apply_url=url,
                deadline=deadline,
                employment_type=employment,
                description=description,
            ),
            fetched,
        )


__all__ = [
    "BaykarAdapter",
    "internship_types",
    "open_programs",
    "parse_detail",
    "season_deadlines",
]
