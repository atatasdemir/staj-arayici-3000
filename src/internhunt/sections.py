"""Group a filtered, sorted listing list into the sections of the listings page.

Sections are a display concern only: the API and the CSV export stay flat.
Every listing lands in exactly one section, and keeps the order it arrived in,
so the chosen sort applies inside each section. The one exception is "closing",
which is always nearest deadline first.
"""

from __future__ import annotations

from datetime import date

from internhunt.formatting import days_until

# A deadline this close (in days) moves an open listing to the top section.
CLOSING_SOON_DAYS = 7

# (key, title, hint) in page order.
SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("closing", "Son başvurusu yaklaşanlar", f"{CLOSING_SOON_DAYS} gün içinde kapanıyor"),
    ("match", "Sana uygun ilanlar", "Başlığı veya açıklaması bölümünle eşleşiyor"),
    ("unsure", "Belirsiz", "Bölüm ipucu az, göz atmaya değer"),
    ("saved", "Kaydettiklerim", "Yıldızlı ve kaydedilen ilanlar"),
    ("applied", "Başvurularım", "Başvurulan ve görüşme aşamasındaki ilanlar"),
    ("watch", "Sayfa değişiklikleri", "İzlenen kariyer sayfalarındaki güncellemeler"),
    ("irrelevant", "Alakasız", "Makine mühendisliği yaz stajına uymuyor"),
    ("closed", "Kapananlar", "Süresi dolan, reddedilen veya görmezden gelinen ilanlar"),
)

# Collapsed until the user opens them (unless they are the only result).
COLLAPSED: frozenset[str] = frozenset({"closed"})


def section_key(listing: dict, today: date | None = None) -> str:
    """The section a listing belongs to (needs relevance.annotate() fields)."""
    status = listing.get("status")
    if status in ("rejected", "ignored", "expired"):
        return "closed"
    if listing.get("kind") == "page_change":
        return "watch"
    if status in ("applied", "interview"):
        return "applied"
    kept = status == "saved" or bool(listing.get("starred"))
    if not listing.get("relevant", True):
        return "irrelevant"
    left = days_until(listing.get("deadline"), today)
    if left is not None and 0 <= left <= CLOSING_SOON_DAYS:
        return "closing"
    if kept:
        return "saved"
    if left is not None and left < 0:
        return "closed"
    return "match" if (listing.get("relevance") or 0) >= 2 else "unsure"


def group_listings(listings: list[dict], today: date | None = None) -> list[dict]:
    """Non-empty sections in page order: {key, title, hint, open, listings}."""
    buckets: dict[str, list[dict]] = {}
    for listing in listings:
        buckets.setdefault(section_key(listing, today), []).append(listing)
    if "closing" in buckets:
        buckets["closing"].sort(key=lambda listing: str(listing["deadline"])[:10])
    return [
        {
            "key": key,
            "title": title,
            "hint": hint,
            "open": key not in COLLAPSED or len(buckets) == 1,
            "listings": buckets[key],
        }
        for key, title, hint in SECTIONS
        if key in buckets
    ]
