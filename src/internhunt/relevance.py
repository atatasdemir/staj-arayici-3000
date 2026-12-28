"""Relevance scoring: how well a listing fits a mechanical engineering summer internship.

Sources return plenty of internships that are internships but not *this*
student's internship (marketing, software, finance, HR, ...). Rather than drop
them while scraping, every listing is scored when it is read, so changing the
term lists in config.yaml re-scores the whole database instantly and nothing
is ever lost.

Scoring (title terms weigh most, the description only adds evidence):

- each matching positive title term adds its weight (makine, üretim, kalite ...);
- each matching negative title term subtracts its weight (yazılım, pazarlama ...);
- "not a summer internship" title terms (part time, uzun dönem ...) subtract a
  little: a zorunlu staj is a full-time summer internship;
- a description that names mechanical engineering as a wanted department adds
  a little, so generic "all departments" programs that include makine float up.
  Lists count too ("Makine, Uçak, Otomotiv Mühendisliği"). It never lifts a title
  with a negative term above "unsure";
- technician titles (teknisyen, tekniker) without "mühendis" stay "unsure" at best.

A listing scoring below ``threshold`` (config ``relevance.threshold``, default 0)
is *irrelevant* and hidden from the default listing view. Page-change entries,
starred listings, and listings the user has acted on (saved, applied,
interview, rejected) are never hidden, whatever their score.

Matching is done on Turkish-folded text (İ/ı/ş/ğ/ü/ö/ç -> ASCII, casefolded).
A term matches at the start of a word, so Turkish suffixes still match
("makine" matches "makinesi"); terms of three letters or fewer ("it", "hr",
"ai") must match a whole word. Spaces in a term also match "-", "_" and "/"
("part time" matches "Part-Time").
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from internhunt.text import fold

# Statuses that mean the user already looked at the listing and decided to keep
# track of it; such listings are never hidden by the relevance filter.
PROTECTED_STATUSES: frozenset[str] = frozenset({"saved", "applied", "interview", "rejected"})

# (term, weight). Title matches only.
DEFAULT_POSITIVE: tuple[tuple[str, int], ...] = (
    ("makine", 4),
    ("makina", 4),
    ("mechanical", 4),
    ("mekanik", 3),
    ("mekatronik", 3),
    ("mechatronic", 3),
    ("otomotiv", 3),
    ("automotive", 3),
    ("uretim", 3),
    ("production", 3),
    ("manufacturing", 3),
    ("imalat", 3),
    ("montaj", 2),
    ("assembly", 2),
    ("urun gelistirme", 3),
    ("product development", 3),
    ("ar ge", 3),
    ("ar&ge", 3),
    ("arge", 3),
    ("r&d", 3),
    ("motor teknoloji", 3),
    # These cancel the "commercial", "sales" and "satis" penalties below.
    ("commercial vehicle", 4),
    ("after sales", 5),
    ("aftersales", 5),
    ("satis sonrasi", 5),
    ("tasarim muhendis", 3),
    ("design engineer", 2),
    ("mekanik tasarim", 3),
    ("kalite", 2),
    ("quality", 2),
    ("bakim", 2),
    ("maintenance", 2),
    ("proses", 2),
    ("process engineer", 2),
    ("endustri muhendis", 2),
    ("industrial engineer", 2),
    ("planlama", 1),
    ("otomasyon", 2),
    ("automation", 2),
    ("hvac", 3),
    ("iklimlendirme", 3),
    ("savunma", 2),
    ("havacilik", 2),
    ("aerospace", 2),
    ("stajyer muhendis", 2),
    ("muhendis", 2),
    ("engineering intern", 2),
    ("engineer intern", 2),
    ("field service", 1),
    ("teknik", 1),
)

DEFAULT_NEGATIVE: tuple[tuple[str, int], ...] = (
    ("yazilim", 5),
    ("software", 5),
    ("developer", 5),
    ("devops", 5),
    ("full stack", 5),
    ("frontend", 5),
    ("backend", 5),
    ("siber", 5),
    ("cyber", 5),
    ("guvenlik", 3),
    ("security", 3),
    ("yapay zeka", 5),
    ("ai", 4),
    ("machine learning", 5),
    ("veri", 4),
    ("data", 4),
    ("business intelligence", 5),
    ("it", 5),
    ("information technology", 5),
    ("bilisim", 5),
    ("dijital donusum", 4),
    ("qa", 4),
    ("pazarlama", 5),
    ("marketing", 5),
    ("sosyal medya", 5),
    ("social media", 5),
    ("satis", 5),
    ("sales", 5),
    ("commercial", 4),
    ("business development", 5),
    ("bd", 4),
    ("is gelistirme", 5),
    ("finans", 5),
    ("finance", 5),
    ("financial", 5),
    ("muhasebe", 5),
    ("accounting", 5),
    ("maliyet", 4),
    ("audit", 5),
    ("denetim", 4),
    ("insan kaynaklari", 5),
    ("human resources", 5),
    ("hr", 5),
    ("people & culture", 5),
    ("talent acquisition", 5),
    ("communication", 5),
    ("communcation", 5),
    ("iletisim", 4),
    ("hukuk", 5),
    ("legal", 5),
    ("e-com", 5),
    ("e-commerce", 5),
    ("e-ticaret", 5),
    ("medical", 4),
    ("foreign trade", 4),
    ("dis ticaret", 4),
    ("yonetim ve organizasyon", 4),
    ("hasar", 4),
    ("sustainability", 2),
    ("surdurulebilirlik", 2),
    ("product intern", 3),
    ("urun yonetimi", 3),
    ("rf", 4),
    ("lighting design", 3),
    ("grafik", 4),
    ("graphic", 4),
    ("bilgi teknolojileri", 5),
    ("android", 5),
    ("ui", 5),
    ("nsosyal", 5),
    ("erp", 5),
    ("ogretmen", 5),
    ("egitmen", 5),
    ("itfaiye", 5),
    ("medya iliskileri", 5),
    ("customer support", 5),
    ("customer experience", 5),
    ("musteri deneyimi", 5),
    ("emlak", 5),
    ("gayrimenkul", 5),
    ("real estate", 5),
    ("kargo", 4),
    ("cargo", 4),
    ("dogal dil", 5),
)

# Titles that are internships, but not a full-time summer (zorunlu) internship.
DEFAULT_NOT_SUMMER: tuple[tuple[str, int], ...] = (
    ("part time", 2),
    ("working student", 2),
    ("yari zamanli", 2),
    ("uzun donem", 2),
    ("long term", 2),
    ("6 months", 2),
    ("6 ay", 2),
    ("myo", 3),
    ("meslek yuksekokulu", 3),
)

# Description phrases that name mechanical engineering as a wanted department.
DEFAULT_DESCRIPTION_POSITIVE: tuple[tuple[str, int], ...] = (
    ("makine muhendisligi", 2),
    ("makina muhendisligi", 2),
    ("mechanical engineering", 2),
    ("mekatronik muhendisligi", 1),
)

# "Makine, Uçak, Otomotiv Mühendisliği": Turkish ads write "mühendisliği" once, at
# the end of the list. "makine öğrenmesi" (machine learning) must not match.
_DEPARTMENT_LIST_RE = re.compile(
    r"(?<![a-z0-9])(?:makin[ea]|mechanical)"
    r"(?=\s*(?:,|/|-|\)|ve |veya |and |or |& |muhendis|engineering))"
    r"(?:(?!ogren[im])[^.;:]){0,160}?(?:muhendis|bolum|engineering)"
)

# Programs called "uzun dönem" that are full-time still fit a summer internship.
_LONG_TERMS = frozenset({"uzun donem", "long term"})
_FULL_TIME_RE = re.compile(
    r"full[ -]?time (?:summer )?intern|5 days (?:in )?(?:a|per) week"
    r"|haftanin 5 (?:is )?gunu|haftada 5 (?:is )?gun"
)

_TECHNICIAN_RE = re.compile(r"(?<![a-z0-9])(?:teknisyen|tekniker)")

# The highest score that still means "unsure" (sections.py shows 2 and up as a match).
UNSURE_MAX = 1

# Cap on what the description can add, so a long text listing every
# department never outweighs a clearly off-topic title.
DESCRIPTION_CAP = 2


@lru_cache(maxsize=1024)
def _term_pattern(term: str) -> re.Pattern[str]:
    folded = re.escape(fold(term)).replace(r"\ ", r"[\s\-_/]+")
    # Short terms (it, hr, ai, qa, rf, bd) must be whole words: "it" is in "with".
    tail = r"(?![a-z0-9])" if len(fold(term)) <= 3 else ""
    return re.compile(rf"(?<![a-z0-9]){folded}{tail}")


def _config_list(data: dict, key: str) -> list:
    """A list from the ``relevance`` section; plain text would be read letter by letter."""
    value = data.get(key) or []
    if not isinstance(value, list):
        raise ValueError(f"relevance.{key} must be a list, e.g. [{value}]")
    return value


def _parse_terms(raw: list, default_weight: int) -> list[tuple[str, int]]:
    """Config terms: plain strings (default weight) or {term, weight} mappings."""
    terms: list[tuple[str, int]] = []
    for item in raw:
        if isinstance(item, dict):
            term = str(item.get("term", "")).strip()
            weight = int(item.get("weight", default_weight))
        else:
            term, weight = str(item).strip(), default_weight
        if term:
            terms.append((term, weight))
    return terms


@dataclass(frozen=True)
class RelevanceRules:
    positive: tuple[tuple[str, int], ...] = DEFAULT_POSITIVE
    negative: tuple[tuple[str, int], ...] = DEFAULT_NEGATIVE
    not_summer: tuple[tuple[str, int], ...] = DEFAULT_NOT_SUMMER
    description_positive: tuple[tuple[str, int], ...] = DEFAULT_DESCRIPTION_POSITIVE
    threshold: int = 0
    enabled: bool = True

    @classmethod
    def from_config(cls, data: dict | None) -> "RelevanceRules":
        """Build rules from config.yaml's ``relevance`` mapping.

        ``positive`` / ``negative`` add to the built-in lists (weight 3 by
        default); ``ignore`` removes built-in terms by name.
        """
        data = data or {}
        if not isinstance(data, dict):
            raise ValueError("relevance must be a mapping")
        try:
            threshold = int(data.get("threshold", 0))
        except (TypeError, ValueError):
            raise ValueError("relevance.threshold must be a number") from None
        ignore = {fold(str(t)) for t in _config_list(data, "ignore")}

        def merge(builtin, extra):
            kept = [(t, w) for t, w in builtin if fold(t) not in ignore]
            return tuple(kept + extra)

        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError(f"relevance.enabled must be true or false, got {enabled!r}")
        return cls(
            positive=merge(DEFAULT_POSITIVE, _parse_terms(_config_list(data, "positive"), 3)),
            negative=merge(DEFAULT_NEGATIVE, _parse_terms(_config_list(data, "negative"), 3)),
            not_summer=merge(DEFAULT_NOT_SUMMER, []),
            description_positive=DEFAULT_DESCRIPTION_POSITIVE,
            threshold=threshold,
            enabled=enabled,
        )


@dataclass
class Relevance:
    score: int
    reasons: list[str] = field(default_factory=list)


def _matches(text: str, terms) -> list[tuple[str, int]]:
    return [(term, weight) for term, weight in terms if _term_pattern(term).search(text)]


def score(title: str, description: str = "", rules: RelevanceRules | None = None) -> Relevance:
    total, reasons = _score(title or "", description or "", rules or RelevanceRules())
    return Relevance(total, list(reasons))


# Every page view scores every listing, and their text rarely changes, so results
# are kept. A pure function of its arguments: new text or new rules miss the cache.
@lru_cache(maxsize=4096)
def _score(title: str, description: str, rules: RelevanceRules) -> tuple[int, tuple[str, ...]]:
    folded_title = fold(title)
    folded_description = fold(description)
    total = 0
    off_topic = False
    reasons: list[str] = []
    for terms, sign, note in (
        (rules.positive, 1, ""),
        (rules.negative, -1, ""),
        (rules.not_summer, -1, " (yaz stajı değil)"),
    ):
        for term, weight in _matches(folded_title, terms):
            if fold(term) in _LONG_TERMS and _FULL_TIME_RE.search(folded_description):
                continue
            total += sign * weight
            off_topic = off_topic or terms is rules.negative
            reasons.append(f"{'+' if sign > 0 else '-'}{weight} {term}{note}")
    if description:
        hits = _matches(folded_description, rules.description_positive)
        found = sum(weight for _, weight in hits)
        if _DEPARTMENT_LIST_RE.search(folded_description):
            found += DESCRIPTION_CAP
        bonus = min(found, DESCRIPTION_CAP)
        if off_topic:
            bonus = min(bonus, max(UNSURE_MAX - total, 0))
        if bonus:
            total += bonus
            reasons.append(f"+{bonus} açıklamada makine mühendisliği")
    if total > UNSURE_MAX and _TECHNICIAN_RE.search(folded_title) and "muhendis" not in folded_title:
        total = UNSURE_MAX
        reasons.append(f"en çok {UNSURE_MAX}: teknisyen/tekniker")
    return total, tuple(reasons)


def can_be_relevant(title: str, rules: RelevanceRules) -> bool:
    """False when no description could lift this title over the threshold."""
    if not rules.enabled:
        return True
    return score(title, rules=rules).score + DESCRIPTION_CAP >= rules.threshold


def annotate(listing: dict, rules: RelevanceRules) -> dict:
    """Add ``relevance``, ``relevance_reasons`` and ``relevant`` to a listing dict."""
    if listing.get("kind") == "page_change":
        listing["relevance"] = None
        listing["relevance_reasons"] = []
        listing["relevant"] = True
        return listing
    result = score(listing.get("title", ""), listing.get("description", ""), rules)
    listing["relevance"] = result.score
    listing["relevance_reasons"] = result.reasons
    listing["relevant"] = (
        not rules.enabled
        or result.score >= rules.threshold
        or bool(listing.get("starred"))
        or listing.get("status") in PROTECTED_STATUSES
    )
    return listing


def apply(
    listings: list[dict],
    rules: RelevanceRules,
    *,
    show_irrelevant: bool = False,
    sort_by_relevance: bool = False,
) -> tuple[list[dict], int]:
    """Score every listing; return (visible listings, number hidden)."""
    for listing in listings:
        annotate(listing, rules)
    if show_irrelevant:
        visible = listings
    else:
        visible = [listing for listing in listings if listing["relevant"]]
    if sort_by_relevance:
        # Stable sort: ties keep the SQL order (newest first by default).
        visible = sorted(
            visible,
            key=lambda listing: -(listing["relevance"] if listing["relevance"] is not None else 99),
        )
    return visible, len(listings) - len(visible)


def query_listings(db, rules: RelevanceRules, filters: dict) -> tuple[list[dict], int]:
    """``db.list_listings(**filters)`` plus relevance scoring and hiding.

    ``filters`` may carry ``show_irrelevant`` (bool) and ``sort="relevance"``,
    which the database layer does not know about.
    """
    db_filters = dict(filters)
    show_irrelevant = bool(db_filters.pop("show_irrelevant", False))
    sort_by_relevance = db_filters.get("sort") == "relevance"
    if sort_by_relevance:
        db_filters["sort"] = "first_seen"
    return apply(
        db.list_listings(**db_filters),
        rules,
        show_irrelevant=show_irrelevant,
        sort_by_relevance=sort_by_relevance,
    )
