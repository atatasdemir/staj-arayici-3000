"""HTML, JSON-LD and location helpers shared by the source adapters.

Site-specific selectors and URL patterns stay in each adapter; only parsing
that means the same thing on every site belongs here.
"""

from __future__ import annotations

import json
import re
from datetime import date
from html import unescape

from internhunt.text import fold

_TAG_RE = re.compile(r"<[^>]+>")
_INLINE_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_BLOCK_END_RE = re.compile(r"<(?:br|/p|/div|/li|/h[1-6]|/tr)\s*/?>", re.I)
_BLOCK_OR_CELL_END_RE = re.compile(r"<(?:br|/p|/div|/li|/h[1-6]|/tr|/td|/th)\s*/?>", re.I)
_JSONLD_RE = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S | re.I
)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+90[\s.-]*)?5\d{2}[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)"
    r"|(?<!\d)(?:\+90[\s.-]*)?0\d{2,3}[\s.-]*\d{3}[\s.-]*\d{2}[\s.-]*\d{2}(?!\d)"
)


# ----------------------------------------------------------------------- text


def clean_text(raw: str | None, *, tag_as: str = "") -> str:
    """One line of text from an HTML fragment. `tag_as` replaces each tag."""
    text = unescape(_TAG_RE.sub(tag_as, raw or ""))
    return _INLINE_SPACE_RE.sub(" ", text).strip()


def html_to_text(html: str | None, *, split_cells: bool = False) -> str:
    """Readable plain text: block elements become line breaks, blank lines go.

    `split_cells` also puts every table cell on its own line.
    """
    if not html:
        return ""
    block_end = _BLOCK_OR_CELL_END_RE if split_cells else _BLOCK_END_RE
    text = unescape(_TAG_RE.sub("", block_end.sub("\n", html)))
    lines = (_INLINE_SPACE_RE.sub(" ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def node_text(node) -> str:
    """One line of text from a BeautifulSoup node; "" when the node is missing."""
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def extract_contacts(text: str | None) -> tuple[str, str]:
    """(email, phone) actually written in the text; empty strings if none.

    Pass only the job description, never the whole page: footers have contacts too.
    """
    email = _EMAIL_RE.search(text or "")
    phone = _PHONE_RE.search(text or "")
    return (email.group(0) if email else ""), (phone.group(0) if phone else "")


# -------------------------------------------------------------------- JSON-LD


def jsonld_objects(html: str | None, *, entity_encoded: bool = False) -> list[dict]:
    """Every JSON-LD object on the page, with lists and "@graph" flattened.

    `entity_encoded` is for pages that HTML-escape the JSON itself.
    """
    objects: list[dict] = []
    for block in _JSONLD_RE.findall(html or ""):
        try:
            # strict=False: some sites leave raw line breaks inside the texts.
            data = json.loads(unescape(block) if entity_encoded else block, strict=False)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if not isinstance(item, dict):
                continue
            graph = item.get("@graph")
            if isinstance(graph, list):
                objects.extend(node for node in graph if isinstance(node, dict))
            else:
                objects.append(item)
    return objects


def find_job_posting(html: str | None, *, entity_encoded: bool = False) -> dict | None:
    """The page's first schema.org JobPosting, or None."""
    for item in jsonld_objects(html, entity_encoded=entity_encoded):
        types = item.get("@type")
        for name in types if isinstance(types, list) else [types]:
            if str(name).lower() == "jobposting":
                return item
    return None


def posting_location(
    posting: dict,
    fields: tuple[str, ...] = ("addressLocality", "addressRegion", "addressCountry"),
) -> str:
    """"Gebze, Kocaeli, TR" from a JobPosting's jobLocation; "" if it has no address."""
    place = posting.get("jobLocation")
    address = place.get("address") if isinstance(place, dict) else None
    if not isinstance(address, dict):
        return ""
    parts = (str(address.get(name) or "").strip() for name in fields)
    return ", ".join(part for part in parts if part)


def posting_employment_type(posting: dict) -> str:
    """employmentType as text; the first one when the posting lists several."""
    value = posting.get("employmentType")
    if isinstance(value, list) and value:
        return str(value[0])
    return value if isinstance(value, str) else ""


def posting_company(posting: dict) -> tuple[str, str]:
    """(name, website) of a JobPosting's hiringOrganization."""
    organization = posting.get("hiringOrganization")
    if not isinstance(organization, dict):
        return "", ""
    website = organization.get("sameAs")
    return (
        str(organization.get("name") or "").strip(),
        website.strip() if isinstance(website, str) else "",
    )


# ------------------------------------------------------------------ locations

COUNTRY_LABELS: frozenset[str] = frozenset(
    {
        "tr", "türkiye", "turkiye", "turkey",
        "de", "almanya", "germany",
        "nl", "hollanda", "netherlands",
        "fr", "fransa", "france",
        "gb", "uk", "ingiltere", "united kingdom",
        "it", "italya", "italy",
        "es", "ispanya", "spain",
        "us", "usa", "amerika", "united states",
        "az", "azerbaycan",
        "ru", "rusya",
        "romanya", "romania",
        "polonya", "poland",
        "bulgaristan", "bulgaria",
        "gürcistan", "georgia",
        "ırak", "iran", "suriye", "kuveyt", "katar", "suudi arabistan",
    }
)  # fmt: skip


def is_country_level_location(location: str | None) -> bool:
    """True when the location names no city, so a city filter must not reject it.

    Three shapes were seen live: an empty string, a bare uppercase country code
    ("TR"), and a country name ("Türkiye").
    """
    raw = (location or "").strip()
    is_country_code = len(raw) <= 3 and raw.isalpha() and raw.isupper()
    return not raw or is_country_code or raw.casefold() in COUNTRY_LABELS


def match_cities(wanted: list[str], city_map: dict[str, str]) -> tuple[list[str], list[str]]:
    """Match configured city names against a site's {label: id} filter options.

    Returns (city ids, configured names with no match).
    """
    id_by_name = {fold(label): city_id for label, city_id in city_map.items() if city_id}
    ids: list[str] = []
    unmatched: list[str] = []
    for name in wanted:
        city_id = id_by_name.get(fold(name))
        if city_id is None:
            unmatched.append(name)
        elif city_id not in ids:
            ids.append(city_id)
    return ids, unmatched


# ---------------------------------------------------------------------- dates

_MONTHS: dict[str, int] = {
    "ocak": 1, "subat": 2, "mart": 3, "nisan": 4, "mayis": 5, "haziran": 6,
    "temmuz": 7, "agustos": 8, "eylul": 9, "ekim": 10, "kasim": 11, "aralik": 12,
}  # fmt: skip


def parse_tr_date(value: str | None) -> str | None:
    """'30 Aralık 2026' | '05.11.2026' | '2026-12-30' -> ISO date, else None."""
    raw = (value or "").strip()
    if m := re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw):
        # Only padded, never checked: sites that send ISO dates send real ones.
        return f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}"
    if m := re.match(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", raw):
        day, month, year = int(m[1]), int(m[2]), int(m[3])
        if year < 100:
            year += 2000
    elif m := re.match(r"(\d{1,2})\s+([A-Za-zçğıöşüÇĞİÖŞÜ]+)\s+(\d{4})", raw):
        day, month, year = int(m[1]), _MONTHS.get(fold(m[2]), 0), int(m[3])
    else:
        return None
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None
