"""Source registry: adapter ids, display labels, and adapter lookup.

A new source = a new adapter module here behind `SourceAdapter`. Adapters are
imported lazily so config/UI code never pulls in httpx or parser modules
unnecessarily (and to avoid import cycles: config -> sources -> adapter).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from internhunt.sources.base import SourceAdapter

SOURCE_LABELS: dict[str, str] = {
    "youthall": "Youthall",
    "kariyernet": "Kariyer.net",
    "linkedin": "LinkedIn",
    "anbean": "Anbean",
    "kampusum": "Kampüsüm",
    "eleman": "Eleman.net",
    "youthside": "Youthside",
    "kockariyerim": "Koç Kariyerim",
    "hirex": "Hirex (Mercedes-Benz Türk)",
    "tusas": "TUSAŞ",
    "hrpeak": "HRPeak (Roketsan)",
    "baykar": "Baykar",
    "pagewatcher": "Sayfa izleyici",
}

# Every known source is enabled unless config.yaml says otherwise - except
# sources with ToS/robots uncertainty or explicit restrictions ship disabled and
# must be enabled knowingly (see NOTES.md here).
# Disabled by default: youthall (ToS prohibits scraping), kariyernet (WAF/terms
# unverifiable), linkedin (robots/UA prohibit scraping), anbean (terms 404 /
# unverifiable), kampusum (content-signal restrictions; terms no explicit
# scraping ban found but not fully verified), eleman (terms 404 / unverifiable),
# kockariyerim, hirex, baykar, tusas, hrpeak (robots.txt allows; no terms of use found).
DEFAULT_SOURCES: dict[str, bool] = {
    source_id: source_id
    not in (
        "youthall", "kariyernet", "linkedin", "anbean", "kampusum", "eleman",
        "kockariyerim", "hirex", "baykar", "tusas", "hrpeak",
    )
    for source_id in SOURCE_LABELS
}

# Implemented adapters.
ADAPTERS: dict[str, str] = {
    "youthall": "internhunt.sources.youthall:YouthallAdapter",
    "kariyernet": "internhunt.sources.kariyernet:KariyerNetAdapter",
    "linkedin": "internhunt.sources.linkedin:LinkedInAdapter",
    "anbean": "internhunt.sources.anbean:AnbeanAdapter",
    "kampusum": "internhunt.sources.kampusum:KampusumAdapter",
    "eleman": "internhunt.sources.eleman:ElemanAdapter",
    "youthside": "internhunt.sources.youthside:YouthsideAdapter",
    "kockariyerim": "internhunt.sources.kockariyerim:KocKariyerimAdapter",
    "hirex": "internhunt.sources.hirex:HirexAdapter",
    "tusas": "internhunt.sources.tusas:TusasAdapter",
    "hrpeak": "internhunt.sources.hrpeak:HRPeakAdapter",
    "baykar": "internhunt.sources.baykar:BaykarAdapter",
    "pagewatcher": "internhunt.sources.pagewatcher:PageWatcherAdapter",
}


def get_adapter_class(source_id: str) -> type[SourceAdapter] | None:
    """Adapter class for a source id, or None when it does not exist yet."""
    target = ADAPTERS.get(source_id)
    if target is None:
        return None
    module_name, _, class_name = target.partition(":")
    module = __import__(module_name, fromlist=[class_name])
    return getattr(module, class_name)


def implemented_sources() -> list[str]:
    """Source ids that have a real adapter (used by the scrape engine/UI)."""
    return list(ADAPTERS)


__all__ = [
    "ADAPTERS",
    "DEFAULT_SOURCES",
    "SOURCE_LABELS",
    "get_adapter_class",
    "implemented_sources",
]
