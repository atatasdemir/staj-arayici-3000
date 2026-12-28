"""Hirex career pages (https://app.gethirex.com/o/<org>/) - e.g. Mercedes-Benz Türk.

Mercedes-Benz Türk's own internship page links its programs (Summer Stars
zorunlu yaz stajı, PEP uzun dönem) to Hirex job pages, and the org page lists
every open posting (verified live Dec 2026). Config: ``hirex_orgs`` (org slugs).

Site facts (verified live in a browser, Dec 2026):

- robots.txt: 404 (none). No terms-of-use link on the public org page, so the
  adapter ships DISABLED by default (``DEFAULT_SOURCES``); enable knowingly.
- The org page is server-rendered (HTMX app): ``div.job-card`` per posting
  with ``data-employment-type`` (``INTERNSHIP``, ``FULL_TIME``, ``PART_TIME``,
  ``CONTRACT``, ``TEMPORARY``, ``VOLUNTEER``) and ``data-workplace-type``
  (``REMOTE``/``HYBRID``/``ON_SITE``); title link ``a[href^="/o/<org>/"] span``.
  Grouped in ``div.department-section``. All filtering is client-side
  JavaScript, so the adapter reads all cards and filters itself.
- No cards is a valid state: the page still carries its "Açık İlanlar" page
  title, which is a plain ``div`` (checked in the served HTML, 24 Dec 2026). A
  page without that text in its body is treated as broken.
- A closed posting's URL redirects to the org page (seen for the 2026 Summer
  Stars link), so old links simply disappear from the list.
- Detail pages have no JSON-LD: ``h1`` title, ``div.job-description`` text.
  The "Başvur" button opens an on-page application form (never submitted);
  ``apply_url`` is the detail page.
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
from internhunt.sources.parsing import node_text

BASE_URL = "https://app.gethirex.com"
INTERNSHIP_TYPE = "INTERNSHIP"
WORKPLACE_LABELS = {"REMOTE": "Uzaktan", "HYBRID": "Hibrit", "ON_SITE": "Yerinde"}


def org_url(slug: str) -> str:
    return f"{BASE_URL}/o/{slug.strip('/')}/"


def _company_from_title(soup: BeautifulSoup) -> str:
    title = node_text(soup.title)
    return title.split(" - ")[0].strip() if " - " in title else ""


def parse_org(html: str, page_url: str) -> tuple[list[dict], str]:
    """(cards, company name). Raises SourceError when the page is not an org list."""
    soup = BeautifulSoup(html, "html.parser")
    # Any element: the site's own markup for this title is a div, not a heading.
    if soup.body is None or soup.body.find(string=re.compile(r"^\s*Açık İlanlar\s*$")) is None:
        raise SourceError(f"hirex: no 'Açık İlanlar' list on {page_url} - page structure changed")
    company = _company_from_title(soup)
    cards: list[dict] = []
    for card in soup.select("div.job-card"):
        link = card.select_one("a[href]")
        if link is None:
            continue
        title = node_text(link)
        if not title:
            continue
        cards.append(
            {
                "title": title,
                "url": urljoin(page_url, link["href"]),
                "employment_type": card.get("data-employment-type", ""),
                "workplace": WORKPLACE_LABELS.get(card.get("data-workplace-type", ""), ""),
                "department": card.get("data-department-name", ""),
            }
        )
    # Every posting links to /o/<org>/<id>--<title>/.
    if not cards and soup.select('a[href*="/o/"][href*="--"]'):
        raise SourceError(f"hirex: job links but no readable card on {page_url} - page structure changed")
    return cards, company


def parse_detail(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    body = soup.select_one("div.job-description")
    lines: list[str] = []
    if body is not None:
        for item in body.find_all(["p", "li", "h2", "h3", "h4"]):
            line = node_text(item)
            if line:
                lines.append(("- " if item.name == "li" else "") + line)
    return {
        "title": node_text(soup.find("h1")),
        "company": _company_from_title(soup),
        "description": "\n".join(lines),
    }


class HirexAdapter(SourceAdapter):
    id = "hirex"

    def __init__(self, http: HttpClient, log=None, orgs: list[str] | None = None) -> None:
        super().__init__(http, log=log)
        self.orgs = [o.strip() for o in (orgs or []) if o and o.strip()]

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not self.orgs:
            raise SourceError("hirex: no org slugs configured (config: hirex_orgs)")
        self.skip_expiry = False
        listings: list[Listing] = []
        failures: list[str] = []
        for slug in self.orgs:
            url = org_url(slug)
            try:
                response = self.http.get(url)
                cards, company = parse_org(response.text, str(response.url))
            except SourceError as exc:
                failures.append(f"{slug}: {exc}")
                self.report_problem(f"hirex/{slug}: {exc}")
                continue
            interns = [
                c for c in cards
                if c["employment_type"] == INTERNSHIP_TYPE or has_internship_signal(c["title"])
            ]
            self.log(
                f"hirex/{slug}: {len(cards)} open posting(s), {len(interns)} internship(s)",
                "info",
            )
            # Single-company page: keywords and cities never drop postings
            # (locations are not on the cards; the relevance filter judges fit).
            for card in interns:
                listings.append(self._to_listing(card, company or slug))
        if failures:
            self.skip_expiry = True
            if len(failures) == len(self.orgs):
                raise SourceError("hirex: every org page failed - " + "; ".join(failures))
        return listings

    def _to_listing(self, card: dict, company: str) -> Listing:
        detail: dict = {}
        try:
            detail = parse_detail(self.http.get(card["url"]).text)
        except SourceError as exc:
            self.log(f"hirex: detail failed, storing card data only: {card['url']} ({exc})", "warning")
        employment = "Staj" if card["employment_type"] == INTERNSHIP_TYPE else card["employment_type"]
        if card["workplace"]:
            employment = f"{employment} ({card['workplace']})" if employment else card["workplace"]
        return Listing(
            title=card["title"],
            company=detail.get("company") or company,
            url=card["url"],
            apply_url=card["url"],
            employment_type=employment,
            description=detail.get("description", ""),
        )


__all__ = ["HirexAdapter", "org_url", "parse_detail", "parse_org"]
