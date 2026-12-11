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

    def __init__(self, http: HttpClient, log: Callable[..., None] | None = None, watchers: list[dict] | None = None, db=None) -> None:
        super().__init__(http, log=log)
        # watchers = [{"name": str, "url": str, "css_selector": str | None}, ...]
        self.watchers = watchers or []
        self.db = db

    # -- search (satisfy interface; pagewatcher does not keyword-search) --

    def search(self, keywords: list[str], locations: list[str]) -> list[Listing]:
        if not self.watchers:
            self.log("no watchers configured (config: watchers)", "warning")
            return []

        if not self.db:
            raise SourceError("pagewatcher: db not provided to adapter")

        results: list[Listing] = []
        errors: list[str] = []

        for entry in self.watchers:
            name = entry.get("name", "unknown")
            url = entry.get("url", "")
            css_selector = entry.get("css_selector")
            if not url:
                continue

            try:
                listing = self.watch_one(name, url, css_selector)
                if listing:
                    results.append(listing)
            except SourceError as exc:
                errors.append(f"{name}: {exc}")
                self.log(f"watch {name} failed: {exc}", "warning")

        if errors and len(errors) == len(self.watchers):
            raise SourceError(f"all {len(self.watchers)} watched URLs failed: {'; '.join(errors)}")

        return results

    # -- per-URL watching ---------------------------------------------------

    def watch_one(self, name: str, url: str, css_selector: str | None) -> Listing | None:
        """Watch a single URL and return a page_change listing if content changed."""
        try:
            html = self.http.get(url).text
        except SourceError as exc:
            self.log(f"watch {name} fetch failed: {exc}", "warning")
            raise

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
            return None

        current_hash = _page_hash(text)

        # Look up last stored hash in DB
        stored = self.db.get_pagewatcher_state(url)
        if stored:
            last_hash, last_text = stored
            if current_hash == last_hash:
                # No change
                return None
            # Content changed → create a page_change listing
            self.db.upsert_pagewatcher_state(url, current_hash, text)
            diff_text = self._compute_diff(last_text, text)
            return Listing(
                title=f"Page changed: {name}",
                company=name,
                location="",
                url=url,
                description=diff_text,
                kind="page_change",
            )
        else:
            # First time seeing this URL → store initial state
            self.db.upsert_pagewatcher_state(url, current_hash, text)
            return None

    def _compute_diff(self, old_text: str, new_text: str) -> str:
        """Simple diff showing what changed."""
        old_lines = old_text.splitlines()
        new_lines = new_text.splitlines()
        added = [l for l in new_lines if l not in old_lines]
        removed = [l for l in old_lines if l not in new_lines]
        parts = []
        if added:
            parts.append("Added:\n" + "\n".join(added[:20]))
        if removed:
            parts.append("Removed:\n" + "\n".join(removed[:20]))
        return "\n\n".join(parts) if parts else "(content changed)"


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
