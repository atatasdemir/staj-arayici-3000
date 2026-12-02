"""Source registry: adapter ids and display labels.

Milestone 2 adds the adapter modules (one per source) behind the common
`search(keywords, locations) -> list[Listing]` interface. This module only
holds what the config/UI need before any adapter exists.
"""

from __future__ import annotations

SOURCE_LABELS: dict[str, str] = {
    "youthall": "Youthall",
    "kariyernet": "Kariyer.net",
    "linkedin": "LinkedIn",
    "anbean": "Anbean",
    "kampusum": "Kampüsüm",
    "eleman": "Eleman.net",
    "youthside": "Youthside",
    "pagewatcher": "Sayfa izleyici",
}

# Every known source is enabled unless config.yaml says otherwise.
DEFAULT_SOURCES: dict[str, bool] = {source_id: True for source_id in SOURCE_LABELS}
