"""Group a filtered, sorted listing list into the sections of the listings page.

Sections are a display concern only: the API and the CSV export stay flat.
Every listing lands in exactly one section, and keeps the order it arrived in,
so the chosen sort applies inside each section. Two exceptions: "closing" is
always nearest deadline first, and "fresh" shows clear matches before unsure ones.

Inside a section, a company with many listings (Baykar posts over a hundred at
once) becomes one expandable entry, so it cannot bury everyone else. Its best
matches come first; the chosen sort only orders equally relevant ones.
"""

from __future__ import annotations

from datetime import date

from internhunt.formatting import days_until, is_recent
from internhunt.text import fold

# A deadline this close (in days) moves an open listing to the top section.
CLOSING_SOON_DAYS = 7

# Undecided listings found in the last few days have a section of their own.
FRESH_DAYS = 3

# relevance.py scores from here on count as a clear match.
MATCH_SCORE = 2

# (key, title, hint) in page order.
SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("closing", "Son başvurusu yaklaşanlar", f"{CLOSING_SOON_DAYS} gün içinde kapanıyor"),
    # Near the top: for some companies this is the only sign that applications opened.
    ("watch", "Sayfa değişiklikleri", "İzlenen kariyer sayfalarındaki güncellemeler"),
    ("fresh", "Yeni gelenler", f"Son {FRESH_DAYS} günde bulundu, sana uygun olanlar önce"),
    ("match", "Sana uygun ilanlar", "Başlığı veya açıklaması bölümünle eşleşiyor"),
    ("unsure", "Belirsiz", "Bölüm ipucu az, göz atmaya değer"),
    ("saved", "Kaydettiklerim", "Kaydettiğin ilanlar"),
    ("applied", "Başvurularım", "Başvurulan ve görüşme aşamasındaki ilanlar"),
    ("irrelevant", "Alakasız", "Makine mühendisliği yaz stajına uymuyor"),
    ("closed", "Kapananlar", "Süresi dolan, reddedilen veya gizlediğin ilanlar"),
)

# Collapsed until the user opens them (unless they are the only result).
COLLAPSED: frozenset[str] = frozenset({"closed"})

# This many listings of one company in one section are shown as a single entry.
COMPANY_GROUP_MIN = 6

# Never grouped: short lists the user made, where every row matters.
UNGROUPED: frozenset[str] = frozenset({"saved", "applied", "watch"})


def section_key(listing: dict, today: date | None = None) -> str:
    """The section a listing belongs to (needs relevance.annotate() fields)."""
    status = listing.get("status")
    if status in ("rejected", "ignored", "expired"):
        return "closed"
    if listing.get("kind") == "page_change":
        return "watch"
    if status in ("applied", "interview"):
        return "applied"
    if not listing.get("relevant", True):
        return "irrelevant"
    left = days_until(listing.get("deadline"), today)
    if left is not None and 0 <= left <= CLOSING_SOON_DAYS:
        return "closing"
    if status == "saved":
        return "saved"
    if left is not None and left < 0:
        return "closed"
    if is_recent(listing.get("first_seen"), FRESH_DAYS):
        return "fresh"
    return "match" if _is_match(listing) else "unsure"


def _is_match(listing: dict) -> bool:
    return (listing.get("relevance") or 0) >= MATCH_SCORE


def section_entries(key: str, listings: list[dict]) -> list[dict]:
    """The rows of one section: single listings and company groups.

    Every entry has `listings`; a group also has `company` (else ""). A group
    stands where its first listing was. Saved listings stay outside it, so they are always visible.
    """
    by_company: dict[str, list[dict]] = {}
    if key not in UNGROUPED:
        for listing in listings:
            if listing.get("company") and listing.get("status") != "saved":
                by_company.setdefault(fold(listing["company"]), []).append(listing)
    entries: list[dict] = []
    placed: set[str] = set()
    for listing in listings:
        company = fold(listing.get("company") or "")
        members = [] if listing.get("status") == "saved" else by_company.get(company, [])
        if len(members) < COMPANY_GROUP_MIN:
            entries.append({"company": "", "listings": [listing]})
        elif company not in placed:
            placed.add(company)
            entries.append(_company_group(company, members))
    return entries


def _company_group(key: str, members: list[dict]) -> dict:
    members = sorted(members, key=lambda listing: -(listing.get("relevance") or 0))
    deadlines = [str(item.get("deadline") or "")[:10] for item in members]
    dated = [value for value in deadlines if days_until(value) is not None]
    return {
        "key": key,
        "company": members[0]["company"],
        "listings": members,
        "deadline": min(dated, default=""),
        "same_deadline": len(set(deadlines)) == 1,
        "open": False,
    }


def group_listings(listings: list[dict], today: date | None = None) -> list[dict]:
    """Non-empty sections in page order: {key, title, hint, open, listings, entries}."""
    buckets: dict[str, list[dict]] = {}
    for listing in listings:
        buckets.setdefault(section_key(listing, today), []).append(listing)
    if "closing" in buckets:
        buckets["closing"].sort(key=lambda listing: str(listing["deadline"])[:10])
    if "fresh" in buckets:
        buckets["fresh"].sort(key=lambda listing: not _is_match(listing))
    sections = [
        {
            "key": key,
            "title": title,
            "hint": hint,
            "open": key not in COLLAPSED or len(buckets) == 1,
            "listings": buckets[key],
            "entries": section_entries(key, buckets[key]),
        }
        for key, title, hint in SECTIONS
        if key in buckets
    ]
    if len(sections) == 1 and len(sections[0]["entries"]) == 1:
        sections[0]["entries"][0]["open"] = True  # nothing else on the page
    return sections
