"""HRPeak portal (Roketsan) parsing and adapter tests - saved HTML fixtures only.

Fixtures were saved from kariyer.roketsan.com.tr in Dec 2026 (trimmed). No live network.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from internhunt.sources.base import HttpClient, SourceError
from internhunt.sources.hrpeak import (
    HRPeakAdapter,
    jobs_url,
    parse_detail,
    parse_jobs,
    site_company,
)

FIXTURES = Path(__file__).parent / "fixtures"
JOBS_HTML = (FIXTURES / "hrpeak_jobs.html").read_text(encoding="utf-8")
DETAIL_HTML = (FIXTURES / "hrpeak_detail.html").read_text(encoding="utf-8")
SITE = "https://kariyer.roketsan.com.tr"
INTERN_URL = f"{SITE}/2c7fwdpe2m5zrgg9gmu9q7t5hs.job"
# One row renamed to an internship, to test the filter.
INTERN_HTML = JOBS_HTML.replace(">Bakım Onarım Mühendisi<", ">Bakım Onarım Stajyeri<")


def _make_http(handler) -> HttpClient:
    return HttpClient(
        delay_min=0, delay_max=0, sleep=lambda _s: None,
        transport=httpx.MockTransport(handler), max_attempts=1,
    )


def _adapter(pages: dict[str, str], sites=(SITE,), detail_status=200):
    logs: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in pages:
            return httpx.Response(200, text=pages[url])
        if url == INTERN_URL:
            return httpx.Response(detail_status, text=DETAIL_HTML)
        return httpx.Response(404, text="")

    adapter = HRPeakAdapter(
        _make_http(handler), log=lambda msg, level="info": logs.append((level, msg)), sites=list(sites)
    )
    return adapter, logs


def test_jobs_url_and_company():
    assert jobs_url(SITE + "/") == f"{SITE}/jobs"
    assert site_company(SITE) == "Roketsan"


def test_parse_jobs():
    rows = parse_jobs(JOBS_HTML, jobs_url(SITE))
    assert len(rows) == 5
    assert rows[0]["location"] == ""  # no city on this row
    assert rows[2] == {
        "title": "Bakım Onarım Mühendisi",
        "location": "İstanbul",
        "posted": "2026-12-04",
        "url": INTERN_URL,
    }


def test_parse_jobs_without_table():
    assert parse_jobs("<html><body>Bakımdayız</body></html>", jobs_url(SITE)) is None


def test_parse_detail():
    detail = parse_detail(DETAIL_HTML)
    assert detail["company"] == "ROKETSAN"
    assert detail["location"] == "İstanbul"
    assert detail["work_mode"] == "Yerinde"
    assert detail["description"].startswith("Şirketimizin İstanbul")
    assert "\n- Hidrolik" in detail["description"]
    assert parse_detail("<html></html>") == {}


def test_search_keeps_only_internships():
    adapter, logs = _adapter({jobs_url(SITE): JOBS_HTML})
    assert adapter.search([], []) == []
    assert adapter.skip_expiry is False
    assert any("5 open position(s), 0 internship(s)" in msg for _, msg in logs)


def test_search_internship_listing():
    adapter, _logs = _adapter({jobs_url(SITE): INTERN_HTML})
    listings = adapter.search([], ["Kocaeli"])  # cities never drop postings
    assert len(listings) == 1
    item = listings[0]
    assert item.title == "Bakım Onarım Stajyeri"
    assert item.company == "Roketsan"
    assert item.location == "İstanbul"
    assert item.posted_date == "2026-12-04"
    assert item.employment_type == "Staj (Yerinde)"
    assert item.url == item.apply_url == INTERN_URL
    assert item.description


def test_search_detail_failure_keeps_row():
    adapter, logs = _adapter({jobs_url(SITE): INTERN_HTML}, detail_status=500)
    listings = adapter.search([], [])
    assert listings[0].company == "Roketsan"  # from the host name
    assert listings[0].description == ""
    assert any("detail failed" in msg for _, msg in logs)


def test_search_page_without_table_warns():
    adapter, logs = _adapter({jobs_url(SITE): "<html><body>Bakımdayız</body></html>"})
    assert adapter.search([], []) == []
    assert adapter.skip_expiry is True
    assert any(level == "warning" and "no positions table" in msg for level, msg in logs)


def test_search_requires_sites():
    adapter, _logs = _adapter({}, sites=())
    with pytest.raises(SourceError, match="hrpeak_sites"):
        adapter.search([], [])


def test_search_one_failing_site_is_isolated():
    adapter, logs = _adapter({jobs_url(SITE): INTERN_HTML}, sites=(SITE, "https://kariyer.example.com"))
    assert len(adapter.search([], [])) == 1
    assert adapter.skip_expiry is True
    assert any("kariyer.example.com" in msg for level, msg in logs if level == "warning")


def test_search_all_sites_failing_raises():
    adapter, _logs = _adapter({})
    with pytest.raises(SourceError, match="every site failed"):
        adapter.search([], [])


def test_job_links_without_readable_rows_mean_the_page_changed():
    html = '<table id="C_G"><tr class="NEW"><td><a href="/x/1.job">Stajyer</a></td></tr></table>'
    with pytest.raises(SourceError, match="structure changed"):
        parse_jobs(html, "https://kariyer.example.com/jobs")
