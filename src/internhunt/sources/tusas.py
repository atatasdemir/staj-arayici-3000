"""TUSAŞ adapter (https://kariyer.tusas.com) - open positions of Türk Havacılık ve Uzay Sanayii.

Site facts (verified live in a browser, Dec 2026):

- robots.txt only disallows ``/iyi_ki_dogdun``. Only a privacy/cookie policy
  is linked, no terms of use, so the adapter ships DISABLED by default
  (``DEFAULT_SOURCES``) like the other unverifiable sources.
- ``/acik-pozisyonlarimiz`` is a Laravel Livewire page whose first response
  is fully server-rendered: every open position is an ``a.oj-job-card`` with
  ``span.oj-job-category``, ``h3.oj-job-title`` and three ``.oj-job-meta``
  spans (city, work type, "Son başvuru: Ara, 31 2026"). The count is the
  ``span`` before "sonuç bulundu"; the empty state is that count at 0 and an
  ``.oj-empty`` box. ``?q=<text>`` filters server-side. All positions were on
  one page (5 in Dec 2026; no pagination markup seen).
- Detail pages (``/ilan-detay/<slug>``) have no JSON-LD: ``h1`` title,
  ``div.jd-rich`` blocks for the text, and a "Hemen Başvur" link to
  basvuru.tai.com.tr (a login-only F5 portal: stored as ``apply_url``, never
  fetched).
- The old job board basvuru.tai.com.tr/jobs now redirects to a login page.
- SKY Discover (the summer "zorunlu staj" program) is announced on ``/sky``
  with "Başvuru Dönemi: Mart 2027"; whether it is posted on this list when it
  opens is not known yet, so the adapter keeps any internship-titled position.

Only positions with an internship signal in the title or category are kept;
the rest are counted in the log. Cities never drop postings (single company,
mostly Ankara); the relevance filter judges fit.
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

BASE_URL = "https://kariyer.tusas.com"
LIST_URL = f"{BASE_URL}/acik-pozisyonlarimiz"
COMPANY = "TUSAŞ"

_WS_RE = re.compile(r"\s+")
_COUNT_RE = re.compile(r"(\d+)\s*sonuç bulundu", re.I)
# "Ara, 31 2026" - Turkish month abbreviation, day, year.
_DEADLINE_RE = re.compile(r"Son başvuru:\s*([A-Za-zÇĞİÖŞÜçğıöşü]+)\.?,?\s*(\d{1,2}),?\s*(\d{4})", re.I)
_MONTH_ABBR = {
    "oca": 1, "sub": 2, "şub": 2, "mar": 3, "nis": 4, "may": 5, "haz": 6,
    "tem": 7, "agu": 8, "ağu": 8, "eyl": 9, "eki": 10, "kas": 11, "ara": 12,
}


def _text(node) -> str:
    return _WS_RE.sub(" ", node.get_text(" ", strip=True)).strip() if node else ""


def parse_deadline(value: str) -> str | None:
    """'Son başvuru: Ara, 31 2026' -> '2026-12-31'."""
    m = _DEADLINE_RE.search(value or "")
    if not m:
        return None
    month = _MONTH_ABBR.get(m.group(1)[:3].lower())
    if not month:
        return None
    from datetime import date

    try:
        return date(int(m.group(3)), month, int(m.group(2))).isoformat()
    except ValueError:
        return None


def parse_list(html: str, page_url: str = LIST_URL) -> tuple[list[dict], int | None]:
    """(cards, total from "N sonuç bulundu" or None when the marker is missing)."""
    soup = BeautifulSoup(html, "html.parser")
    m = _COUNT_RE.search(soup.get_text(" ", strip=True))
    total = int(m.group(1)) if m else None
    cards: list[dict] = []
    for card in soup.select("a.oj-job-card[href]"):
        title = _text(card.select_one(".oj-job-title"))
        if not title:
            continue
        meta = [_text(span) for span in card.select(".oj-job-meta > span")]
        deadline_text = next((part for part in meta if "son başvuru" in part.lower()), "")
        others = [part for part in meta if part and part != deadline_text]
        cards.append(
            {
                "title": title,
                "category": _text(card.select_one(".oj-job-category")),
                "location": others[0] if others else "",
                "work_type": others[1] if len(others) > 1 else "",
                "deadline": parse_deadline(deadline_text),
                "url": urljoin(page_url, card["href"]),
            }
        )
    return cards, total


def parse_detail(html: str) -> dict:
    """Description text and the external apply link of an /ilan-detay page."""
    soup = BeautifulSoup(html, "html.parser")
    lines: list[str] = []
    for block in soup.select("div.jd-rich"):
        for item in block.find_all(["h2", "h3", "h4", "p", "li"]):
            line = _text(item).lstrip("•").strip()
            if line:
                lines.append(("- " if item.name == "li" else "") + line)
    apply_link = next(
        (a["href"] for a in soup.select("a[href]") if "hemen başvur" in _text(a).lower()), ""
    )
    return {
        "title": _text(soup.select_one("h1")),
        "description": "\n".join(lines),
        "apply_url": apply_link,
    }


class TusasAdapter(SourceAdapter):
    id = "tusas"

    def __init__(self, http: HttpClient, log=None) -> None:
        super().__init__(http, log=log)

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        self.skip_expiry = False
        response = self.http.get(LIST_URL)
        cards, total = parse_list(response.text, str(response.url))
        if total is None and not cards:
            raise SourceError(
                "tusas: no result count and no job cards on the open positions page - "
                "page structure changed"
            )
        if total is not None and total > len(cards):
            # More positions than cards: pagination appeared; keep stored ones alive.
            self.skip_expiry = True
            self.log(
                f"tusas: page says {total} position(s) but shows {len(cards)} - "
                "pagination is not handled yet",
                "warning",
            )
        interns = [c for c in cards if has_internship_signal(c["title"], c["category"])]
        self.log(
            f"tusas: {len(cards)} open position(s), {len(interns)} internship(s)",
            "info",
        )
        return [self._to_listing(card) for card in interns]

    def _to_listing(self, card: dict) -> Listing:
        detail: dict = {}
        try:
            detail = parse_detail(self.http.get(card["url"]).text)
        except SourceError as exc:
            self.log(f"tusas: detail failed, storing card data only: {card['url']} ({exc})", "warning")
        employment = card["work_type"]
        if has_internship_signal(card["title"], card["category"]):
            employment = f"Staj ({employment})" if employment else "Staj"
        return Listing(
            title=card["title"],
            company=COMPANY,
            location=card["location"],
            url=card["url"],
            apply_url=detail.get("apply_url") or card["url"],
            deadline=card["deadline"],
            employment_type=employment,
            description=detail.get("description", ""),
        )


__all__ = ["TusasAdapter", "parse_deadline", "parse_detail", "parse_list"]
