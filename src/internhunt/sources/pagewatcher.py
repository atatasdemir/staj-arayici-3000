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

from bs4 import BeautifulSoup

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


# Never visible to a reader, and often different on every request (CSRF tokens,
# Nuxt/Next.js hydration JSON, ...), so they must not reach the hash or the diff.
_NON_CONTENT_TAGS = ("script", "style", "noscript", "template", "svg")

# Prefix of stored hashes. Bump it whenever text extraction changes: state from
# an older version is then re-baselined silently instead of reported as a change.
_HASH_VERSION = "v2:"


def _strip_non_content(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(_NON_CONTENT_TAGS):
        tag.decompose()
    return str(soup)


def _page_hash(text: str) -> str:
    """SHA-256 of the normalized page text, independent of line order.

    Lines are sorted because some sites (TUSAS) shuffle their cards on every
    request; `_compute_diff` is order-insensitive for the same reason.
    """
    lines = (" ".join(line.split()) for line in _norm(text).splitlines())
    normalized = "\n".join(sorted(line for line in lines if line))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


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

        html = _strip_non_content(html)

        # Extract text
        if css_selector:
            # Simple CSS selector extraction: get the innerHTML of the first
            # matching element.  This is a very naive regex-based approach
            # and the selector should target a single element.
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

        current_hash = _HASH_VERSION + _page_hash(text)

        # Look up last stored hash in DB
        stored = self.db.get_pagewatcher_state(url)
        if stored:
            last_hash, last_text = stored
            if not last_hash.startswith(_HASH_VERSION):
                self.db.upsert_pagewatcher_state(url, current_hash, text)
                self.log(f"watch {name}: text extraction changed, baseline reset", "info")
                return None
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
