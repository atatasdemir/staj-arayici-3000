"""Turkish-aware text folding, shared by dedupe keys, relevance and the adapters.

Kept free of other internhunt imports so every module can use it.
"""

from __future__ import annotations

import unicodedata


def strip_diacritics(value: str | None) -> str:
    """Text without accents: "Şişli" -> "Sisli". Case and dotless "ı" are kept."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    # Look at each distinct character once: descriptions are thousands of
    # characters long but only use a few dozen different ones.
    for char in set(decomposed):
        if unicodedata.combining(char):
            decomposed = decomposed.replace(char, "")
    return decomposed


def fold(value: str | None) -> str:
    """Comparison form: no accents, i/ı/İ/I all "i", lowercase, single spaces.

    Dedupe keys stored in the database are built with this: changing its output
    would stop existing listings from matching their next scrape.
    """
    return " ".join(strip_diacritics(value).replace("ı", "i").casefold().split())


def strip_job_page_suffix(title: str, company: str = "") -> str:
    """LinkedIn page title -> job title.

    "Üretim Stajyeri - Firma — Türkiye İş İlanları" -> "Üretim Stajyeri".
    """
    if not title.endswith("İş İlanları") or " — " not in title:
        return title
    head = title.rpartition(" — ")[0]
    if company and head.endswith(f" - {company}"):
        return head[: -len(company) - 3].strip()
    return (head.rpartition(" - ")[0] or head).strip()
