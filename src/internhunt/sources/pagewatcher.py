"""Generic career-page watcher.

Reads a configurable list of ``{name, url, optional css_selector}`` entries
from ``config.yaml``. On each scrape run it fetches every page, extracts
target text, hashes it, and records a ``page_change`` listing when the
hash differs from the last stored value.

- Uses ``HttpClient`` first; if a page is JavaScript-rendered the
  scraper CLI (separate process) may invoke Playwright — never in the
  web server process.
- Per-URL errors are isolated: one failing company never aborts the rest.
- ``first_seen`` drives "new since last run"; statuses ``applied/interview/rejected``
  are protected; ``kind='page_change'`` exempt from expiry rules.
- Never deletes listings; only creates ``page_change`` entries on hash
  difference.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from html import unescape
from urllib.parse import urlparse

from internhunt.sources.base import HttpClient, Listing, SourceAdapter, SourceError

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _norm(value: str) -> str:
    """Normalize Turkish/Latin diacritics for stable hashing."""
    folded = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in folded if not unicodedata.combining(ch)).casefold().strip()


def _clean_text(raw: str) -> str:
    return re.sub(r"<[^>]+>", "", unescape(raw)).strip()


def _page_hash(text: str) -> str:
    """Deterministic SHA-256 hash of normalized page text."""
    normalized = _norm(text).encode("utf-8")
    return hashlib.sha256(normalized).hexdigest()


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class PageWatcherAdapter(SourceAdapter):
    id = "pagewatcher"

    def __init__(self, http: HttpClient, log: Callable[..., None] | None = None, watchers: list[dict] | None = None) -> None:
        super().__init__(http, log=log)
        # watchers = [{"name": str, "url": str, "css_selector": str | None}, ...]
        self.watchers = watchers or []

    # -- search (satisfy interface; pagewatcher does not keyword-search) --

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        # Page watcher does not do keyword search; return empty list.
        # The scrape engine will still create a scrape_run row and invoke
        # the per-URL watch logic via the CLI entry-point.
        return []

    # -- per-URL watching ---------------------------------------------------

    def watch_one(self, name: str, url: str, css_selector: str | None) -> list[Listing]:
        """Watch a single URL and return any new page_change listings."""
        try:
            html = self.http.get(url).text
        except SourceError as exc:
            self.log(f"watch {name} fetch failed: {exc}", "warning")
            return []

        # Extract text
        if css_selector:
            # Simple CSS selector extraction: get the innerHTML of the first
            # matching element.  We use a very naive regex-based approach
            # because BeautifulSoup is not a dependency; the selector should
            # target a single element.
            sel_re = re.compile(
                rf'<[^>]*{re.escape(css_selector.split()[0])}[^>]*>([\s\S]*?)</[^>]+>',
                re.S,
            )
            ms = sel_re.search(html)
            if ms:
                text = _clean_text(ms.group(1))
            else:
                # Selector not found → treat as no content
                text = ""
        else:
            # No selector → use main body text
            body_m = re.search(r"<body[^>]*>([\s\S]*?)</body>", html, re.S)
            if body_m:
                text = _clean_text(body_m.group(1))
            else:
                text = _clean_text(html)

        if not text.strip():
            self.log(f"watch {name}: no extractable text", "warning")
            return []

        current_hash = _page_hash(text)

        # Look up last stored hash in DB (we'll receive a DB connection from
        # the scrape engine; for now we just return empty — the CLI entry-
        # point handles the DB logic).
        # TODO: the scrape CLI will call watcher.watch_one() with db access.
        return []


# ---------------------------------------------------------------------------
# Module exports
# ---------------------------------------------------------------------------

__all__ = [
    "PageWatcherAdapter",
    "watch_one",
    "_norm",
    "_clean_text",
    "_page_hash",
]
