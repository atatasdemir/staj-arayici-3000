"""HRPeak career portals (e.g. https://kariyer.roketsan.com.tr) - one company per site.

HRPeak is a hosted applicant tracking system; companies run it on their own
subdomain. Configure the site roots in ``hrpeak_sites`` (default: Roketsan).

Site facts (Roketsan, verified live in a browser, Dec 2026):

- robots.txt: ``User-agent: *`` with an empty ``Disallow`` (everything
  allowed). No terms of use are linked, so the adapter ships DISABLED by
  default (``DEFAULT_SOURCES``) like the other unverifiable sources.
- ``/jobs`` is a server-rendered ASP.NET page (~11 KB): ``table#C_G`` with
  one ``tr.GR``/``tr.GAR`` row per position: ``a.PL`` title link to
  ``/<id>.job``, an optional ``span.location`` (city) and the publish date
  (``d.m.yyyy``) in the second cell. All 16 positions were on one page.
- Detail pages (``/<id>.job``) have no JSON-LD: ``div.ilan`` > ``h3`` title,
  ``span.kurum`` ("ROKETSAN / İstanbul"), ``div.yayinTarih`` (publish date,
  work mode) and ``div.ilanMetni`` (the text). "İlana Başvur" goes to
  ``/application/start.aspx`` (candidate login): never followed;
  ``apply_url`` is the detail page. No deadline is shown.
- An empty portal was not seen live: a page with neither the table nor any
  ``.job`` link is reported as a warning (empty or changed), never guessed.

Only positions with an internship signal in the title are kept (the rest
are counted in the log). Cities never drop postings (single company); the
relevance filter judges fit.
"""

from __future__ import annotations

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from internhunt.sources.base import (
    HttpClient,
    Listing,
    SourceAdapter,
    SourceError,
    has_internship_signal,
)
from internhunt.sources.parsing import node_text, parse_tr_date

DEFAULT_SITES = ["https://kariyer.roketsan.com.tr"]


def jobs_url(site: str) -> str:
    return site.rstrip("/") + "/jobs"


def site_company(site: str) -> str:
    """Fallback company name from the host: kariyer.roketsan.com.tr -> Roketsan."""
    host = urlparse(site).hostname or site
    parts = [p for p in host.split(".") if p not in {"kariyer", "career", "careers", "www", "com", "tr", "net"}]
    return parts[0].capitalize() if parts else host


def parse_jobs(html: str, page_url: str) -> list[dict] | None:
    """Rows of the jobs table; None when neither the table nor job links exist.

    Raises SourceError when there are job links but no readable row.
    """
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("table#C_G")
    has_links = bool(soup.select('a[href$=".job"]'))
    if table is None and not has_links:
        return None
    rows: list[dict] = []
    for row in soup.select("table#C_G tr.GR, table#C_G tr.GAR"):
        link = row.select_one("a.PL[href]")
        title = node_text(link)
        if link is None or not title:
            continue
        cells = row.find_all("td")
        rows.append(
            {
                "title": title,
                "location": node_text(row.select_one("span.location")),
                "posted": parse_tr_date(node_text(cells[1])) if len(cells) > 1 else None,
                "url": urljoin(page_url, link["href"]),
            }
        )
    if has_links and not rows:
        raise SourceError("job links on /jobs but no readable row - page structure changed")
    return rows


def parse_detail(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    box = soup.select_one("div.ilan")
    if box is None:
        return {}
    kurum = node_text(box.select_one("span.kurum"))
    company, _, city = kurum.partition("/")
    work_mode = ""
    for node in box.select("div.yayinTarih"):
        label = node_text(node.find("span"))
        if label.lower().startswith("çalışma yeri"):
            work_mode = node_text(node).split(":", 1)[-1].strip()
    lines: list[str] = []
    body = box.select_one("div.ilanMetni")
    if body is not None:
        for item in body.find_all(["p", "li"]):
            line = node_text(item)
            if line:
                lines.append(("- " if item.name == "li" else "") + line)
    return {
        "title": node_text(box.find("h3")),
        "company": company.strip(),
        "location": city.strip(),
        "work_mode": work_mode,
        "description": "\n".join(lines),
    }


class HRPeakAdapter(SourceAdapter):
    id = "hrpeak"

    def __init__(self, http: HttpClient, log=None, sites: list[str] | None = None) -> None:
        super().__init__(http, log=log)
        self.sites = [s.strip() for s in (sites if sites is not None else DEFAULT_SITES) if s and s.strip()]

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not self.sites:
            raise SourceError("hrpeak: no sites configured (config: hrpeak_sites)")
        self.skip_expiry = False
        listings: list[Listing] = []
        failures: list[str] = []
        for site in self.sites:
            name = urlparse(site).hostname or site
            try:
                response = self.http.get(jobs_url(site))
                rows = parse_jobs(response.text, str(response.url))
            except SourceError as exc:
                failures.append(f"{name}: {exc}")
                self.report_problem(f"hrpeak/{name}: {exc}")
                continue
            if rows is None:
                self.skip_expiry = True
                self.log(
                    f"hrpeak/{name}: no positions table on /jobs - no open positions, "
                    "or the page changed",
                    "warning",
                )
                continue
            interns = [r for r in rows if has_internship_signal(r["title"])]
            self.log(f"hrpeak/{name}: {len(rows)} open position(s), {len(interns)} internship(s)", "info")
            listings.extend(self._to_listing(row, site) for row in interns)
        if failures:
            self.skip_expiry = True
            if len(failures) == len(self.sites):
                raise SourceError("hrpeak: every site failed - " + "; ".join(failures))
        return listings

    def _to_listing(self, row: dict, site: str) -> Listing:
        detail: dict = {}
        try:
            detail = parse_detail(self.http.get(row["url"]).text)
        except SourceError as exc:
            self.log(f"hrpeak: detail failed, storing row data only: {row['url']} ({exc})", "warning")
        employment = "Staj"
        if detail.get("work_mode"):
            employment += f" ({detail['work_mode']})"
        company = detail.get("company") or site_company(site)
        return Listing(
            title=row["title"],
            company=company.title() if company.isupper() else company,
            location=row["location"] or detail.get("location", ""),
            url=row["url"],
            apply_url=row["url"],
            posted_date=row["posted"],
            employment_type=employment,
            description=detail.get("description", ""),
        )


__all__ = ["HRPeakAdapter", "jobs_url", "parse_detail", "parse_jobs", "site_company"]
